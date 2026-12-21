"""The memory watch's burst record: who the top growers were, at the moment it mattered.

The watch's history keeps per-program totals only (group names, no command lines), so after a burst nobody can
tell which test run, which session or which model load the growth was. When a pass sees memory over a line, an
alert going out, or a jump since the last pass (`ram.burst_jump_points` percentage points of physical memory or
of the commit limit), it writes one record to ram/bursts.jsonl with:

  - the reading, and the reading before a trim when the pass trimmed (the log keeps only the one after);
  - for the biggest programs (`ram.burst_groups`, by private memory) their biggest processes (`ram.burst_procs`
    each): pid, process count, private memory, the command line (credentials scrubbed, cut short) and the owner:
    the Claude Code session up the parent chain (from the session records Claude Code keeps), or the heavy-job
    queue job that started it;
  - on Windows, GPU memory per process and in total, dedicated and shared, from the `GPU Process Memory` and
    `GPU Adapter Memory` counters. Shared GPU memory is system RAM the graphics kernel holds for the card: no
    process's private bytes show it, so it lands in "memory no process holds".

At most one record per `ram.burst_cooldown_minutes`, except that an alert always records. Read-only on the machine;
the record stays in the local ram folder. `gnomonkit ramwatch bursts` prints the newest records.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

GB = 1024 ** 3
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CMD_MAX = 240
PARENT_HOPS = 16
GPU_TOP = 6
_GPU_PS = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$c=Get-Counter -Counter '\\GPU Process Memory(*)\\Dedicated Usage','\\GPU Process Memory(*)\\Shared Usage',"
    "'\\GPU Adapter Memory(*)\\Dedicated Usage','\\GPU Adapter Memory(*)\\Shared Usage' -MaxSamples 1;"
    "$c.CounterSamples | ForEach-Object { [pscustomobject]@{p=$_.Path; v=[int64]$_.CookedValue} } | "
    "ConvertTo-Json -Compress"
)
_PID = re.compile(r"pid_(\d+)_", re.I)


# ---- when ------------------------------------------------------------------------------------------------
def trigger(r: dict, prev_r: dict | None, still: list, alerting: bool, cfg: dict,
            before: dict | None = None) -> str:
    """Why this pass records a burst ("" for no record): an alert, memory over a line, a trim (memory was over a
    line until the trim brought it back: `before` is the reading that made it run), or a jump since the last pass.
    Pure."""
    if alerting:
        return "alert"
    if still:
        return "over a line: " + "; ".join(still)
    if before:
        return "trimmed: physical %s%%, commit %s%% before the trim" % (before.get("used_pct"),
                                                                        before.get("commit_pct"))
    jump = float(cfg.get("burst_jump", 0) or 0)
    if not jump or not r or not prev_r:
        return ""
    for key, what in (("used_pct", "physical"), ("commit_pct", "commit")):
        a, b = prev_r.get(key), r.get(key)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b - a >= jump:
            return "%s rose %.0f points in one pass (%.0f%% to %.0f%%)" % (what, b - a, a, b)
    return ""


def due(why: str, last: float, cfg: dict, now: float) -> bool:
    """An alert always records; anything else waits out `ram.burst_cooldown_minutes`."""
    if not why:
        return False
    return why == "alert" or now - float(last or 0) >= float(cfg.get("burst_cooldown", 0) or 0)


# ---- who -------------------------------------------------------------------------------------------------
def claude_sessions(config_dir: str | None = None) -> dict:
    """{pid: {"session", "cwd"}} from Claude Code's own session records (<config>/sessions/<pid>.json)."""
    base = config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    out = {}
    try:
        names = os.listdir(os.path.join(base, "sessions"))
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(base, "sessions", n), encoding="utf-8") as fh:
                d = json.load(fh)
            out[int(d.get("pid") or n[:-5])] = {"session": str(d.get("sessionId") or "")[:8],
                                                "cwd": str(d.get("cwd") or "")}
        except (OSError, ValueError, TypeError):
            continue
    return out


def queue_jobs(home: str | None = None) -> dict:
    """{pid: {"job", "label", "session"}} for the heavy-job queue's running jobs (queue/state.json)."""
    base = home or os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    try:
        with open(os.path.join(base, "queue", "state.json"), encoding="utf-8-sig") as fh:
            jobs = (json.load(fh) or {}).get("jobs") or []
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for j in jobs:
        if isinstance(j, dict) and j.get("pid"):
            try:
                out[int(j["pid"])] = {"job": j.get("id"), "label": str(j.get("label") or "")[:80],
                                      "session": str(j.get("session") or "")[:8]}
            except (TypeError, ValueError):
                continue
    return out


def owner(pid: int, by_pid: dict, sessions: dict, jobs: dict) -> dict | None:
    """The queue job and the Claude Code session up the parent chain of `pid`, nearest first; None when neither.
    A parent younger than its child is a reused pid, not the parent: the walk stops there."""
    out, seen, cur = {}, set(), by_pid.get(pid)
    for _ in range(PARENT_HOPS):
        if cur is None or cur["pid"] in seen:
            break
        seen.add(cur["pid"])
        if "job" not in out and cur["pid"] in jobs:
            out["job"] = jobs[cur["pid"]]
        if cur["pid"] in sessions:
            out["session"] = dict(sessions[cur["pid"]], pid=cur["pid"])
            break
        parent = by_pid.get(cur.get("ppid"))
        if parent is None or parent.get("created", 0) > cur.get("created", 0):
            break
        cur = parent
    return out or None


def _cmd(text: str, scrub) -> str:
    text = (text or "")[:CMD_MAX * 2]
    try:
        text = scrub(text)
    except Exception:  # noqa: BLE001 - a command line that cannot be scrubbed is not stored
        return "[not stored: the scrubber failed]"
    return text[:CMD_MAX]


def growers(procs: list, n_groups: int, n_procs: int, sessions: dict, jobs: dict, scrub) -> list:
    """The biggest programs by private memory (working set where private is unknown), each with its biggest
    processes, their command lines and owners."""
    from . import ram
    by_pid = {p["pid"]: p for p in procs}
    size = (lambda p: p.get("private") or 0) if any(p.get("private") for p in procs) else (lambda p: p["bytes"])
    acc = {}
    for p in procs:
        acc.setdefault(ram.base_name(p["name"]), []).append(p)
    ranked = sorted(acc.items(), key=lambda kv: -sum(size(p) for p in kv[1]))[:n_groups]
    out = []
    for name, ps in ranked:
        top = sorted(ps, key=lambda p: -size(p))[:n_procs]
        out.append({"name": name, "count": len(ps), "bytes": sum(size(p) for p in ps),
                    "procs": [{"pid": p["pid"], "bytes": size(p), "cmd": _cmd(p.get("cmd") or "", scrub),
                               "owner": owner(p["pid"], by_pid, sessions, jobs)} for p in top]})
    return out


# ---- GPU memory (Windows counters) ----------------------------------------------------------------------
def parse_gpu(samples: list, names: dict) -> dict:
    """{"dedicated", "shared", "top": [{pid, name, dedicated, shared}]} from counter samples [{p, v}]. Pure."""
    per, total = {}, {"dedicated": 0, "shared": 0}
    for s in samples or []:
        if not isinstance(s, dict):
            continue
        path, v = str(s.get("p") or "").lower(), int(s.get("v") or 0)
        kind = "shared" if path.endswith("shared usage") else "dedicated" if path.endswith("dedicated usage") else ""
        if not kind:
            continue
        if "gpu adapter memory" in path:
            total[kind] += v
            continue
        m = _PID.search(path)
        if m:
            d = per.setdefault(int(m.group(1)), {"dedicated": 0, "shared": 0})
            d[kind] += v
    top = sorted(per.items(), key=lambda kv: -(kv[1]["dedicated"] + kv[1]["shared"]))[:GPU_TOP]
    return dict(total, top=[dict(v, pid=pid, name=names.get(pid, "")) for pid, v in top
                            if v["dedicated"] + v["shared"] > 0])


def gpu_memory(names: dict, run=subprocess.run) -> dict | None:
    """GPU memory now (Windows), or None where the counters cannot be read."""
    if os.name != "nt":
        return None
    try:
        r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _GPU_PS], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
        data = json.loads(r.stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return parse_gpu(data if isinstance(data, list) else [data], names)


# ---- the record ------------------------------------------------------------------------------------------
def record(now: float, why: str, r: dict, before: dict | None, procs: list, cfg: dict, sessions: dict,
           jobs: dict, gpu: dict | None, scrub) -> dict:
    """One burst record. Pure given its inputs."""
    rec = {"time": now, "why": why, "reading": {k: r.get(k) for k in ("used_pct", "free", "commit_pct", "commit_free")},
           "groups": growers(procs, int(cfg.get("burst_groups", 4) or 4), int(cfg.get("burst_procs", 3) or 3),
                             sessions, jobs, scrub)}
    if before:
        rec["before_trim"] = {k: before.get(k) for k in ("used_pct", "free", "commit_pct", "commit_free")}
    if gpu is not None:
        rec["gpu"] = gpu
    return rec


def _gb(n) -> str:
    return "%.1f GB" % ((n or 0) / GB)


def lines(rec: dict) -> list:
    """A burst record as plain lines for `ramwatch bursts`."""
    import time
    r = rec.get("reading") or {}
    head = "%s  %s: physical %s%%, commit %s%%" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rec["time"])),
                                                rec.get("why") or "?", r.get("used_pct"), r.get("commit_pct"))
    b = rec.get("before_trim")
    if b:
        head += " (before the trim: physical %s%%, commit %s%%)" % (b.get("used_pct"), b.get("commit_pct"))
    out = [head]
    for g in rec.get("groups") or []:
        out.append("  %-18s %8s in %d process%s" % (g["name"], _gb(g["bytes"]), g["count"],
                                                     "" if g["count"] == 1 else "es"))
        for p in g.get("procs") or []:
            o = p.get("owner") or {}
            who = []
            if o.get("job"):
                who.append("queue job %s" % o["job"].get("job"))
            if o.get("session"):
                who.append("session %s in %s" % (o["session"].get("session"), o["session"].get("cwd")))
            out.append("    pid %-7s %8s  %s%s" % (p["pid"], _gb(p["bytes"]), p.get("cmd") or "",
                                                   ("  [" + "; ".join(who) + "]") if who else ""))
    gpu = rec.get("gpu")
    if gpu:
        out.append("  GPU memory: dedicated %s, shared (system RAM) %s" % (_gb(gpu.get("dedicated")),
                                                                         _gb(gpu.get("shared"))))
        for t in gpu.get("top") or []:
            out.append("    pid %-7s %-18s dedicated %s, shared %s" % (t["pid"], t.get("name") or "?",
                                                                     _gb(t["dedicated"]), _gb(t["shared"])))
    return out
