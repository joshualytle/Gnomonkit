"""gnomonkit ramwatch: a memory watch that runs on its own, on a schedule, with no model turn.

    gnomonkit ramwatch tick [--dry-run]        one pass (what the scheduled task runs): sample, log, act on the
                                               thresholds; --dry-run acts on nothing and says what it would do
    gnomonkit ramwatch status [--json]         the latest reading, the hold signal, game mode, the last trims
    gnomonkit ramwatch history [--hours N]     the trend: what grows fastest, its rate, since when, its owner
    gnomonkit ramwatch bursts [--last N]       who the top growers were (command line, owning session, GPU memory)
                                               at the last jumps, alerts and passes over a line
    gnomonkit ramwatch install [--remove]     register (or remove) the scheduled task, elevated; run it yourself
                                               in a terminal: it asks Windows for administrator rights once
    gnomonkit ramwatch game on|off|status      game mode by hand: window jobs wait, trim once; off ends it
    gnomonkit ramwatch diagnose                why commit is high: asks the elevated task for a fresh breakdown;
                                               the elevated command is only the fallback

Every pass samples free physical memory, the commit charge against its limit and the biggest process groups into a
rolling log (~/.gnomonkit/ram/watch.jsonl; GNOMONKIT_HOME moves it), then on the thresholds in the settings:
  - trim: when physical memory in use is at or over `ram.trim_used_pct`, empty every working set, flush the
    modified list and purge the standby list (`ram.trim_steps`), at most once per `ram.trim_cooldown_minutes`.
    This needs administrator rights, so it happens only in the elevated scheduled task; elsewhere the pass says
    it skipped it. The trim calls Windows itself (NtSetSystemInformation); nothing is downloaded;
  - reap: helper processes that are provably left over (see `reap_candidates`), only names on `ram.reap_names`,
    only after `ram.reap_min_age_minutes`, only in this user's desktop session. `ram.reap` is off, dry-run (the
    default: each candidate is logged to reap.jsonl and nothing is stopped) or on. Never a Claude session,
    never an editor, never a process whose parent is alive and whose worktree still exists;
  - hold: the pass writes ram/pressure.json, which the heavy-job queue (`gnomonkit queue`) and `dispatch.py list`
    read. Heavy jobs hold while memory is over a threshold after the trim (commit included: at or over
    `ram.commit_hold_pct`, or under the `ram.commit_floor_gb` floor);
  - alert: only when a trim did not bring memory back under the thresholds (or there was nothing to trim with),
    at most once per `ram.alert_cooldown_minutes`, through the alert command (the profile's [dispatch]
    alert_command, the same one dispatch uses). Every alert is also kept in pressure.json and the log.

Game mode (see _gamemode.py) is on while `ram/game.json` says so (`ramwatch game on`, optionally for some hours),
a process named in `ram.game_processes` runs, the foreground app fills its screen or a launcher reports a game, and
for `game.linger_minutes` after. Entering it by hand trims once (when the task is installed, and only when no game
is seen yet: see plan); while it lasts the watch does
not trim again (emptying working sets stutters a running game) and sends no alert. Game mode does not hold heavy
jobs here: the queue holds only the jobs that show a window and runs the rest at below-normal priority.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import traceback

from . import _common as C

GB = 1024 ** 3
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TASK_NAME = "Gnomonkit RAM watch"
STALE_FACTOR = 3                 # pressure.json older than this many intervals is stale: no hold, no line
TOP = 8
TRIM_STEPS = {"working_sets": 2, "modified": 3, "standby": 4, "standby_low": 5}   # SYSTEM_MEMORY_LIST_COMMAND
NEVER_REAP = ("claude", "code", "code - insiders", "codium", "explorer", "pwsh", "powershell", "cmd",
              "windowsterminal", "conhost", "wsl", "wslhost", "vmmem", "docker", "com.docker.backend")
WORKTREE_MARK = re.compile(r"[\\/]\.claude[\\/]worktrees[\\/]([^\\/\"' ]+)", re.I)
PATH_TOKEN = re.compile(r"[A-Za-z]:[\\/][^\"'<>|\r\n]*?(?=\s+-|\s*$|\"|'|\s+[A-Za-z]:[\\/])")


# ---- settings ------------------------------------------------------------------------------------------
def _num(key: str) -> float:
    raw, _ = C.setting(key)
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = float(C.SCHEMA_BY_KEY[key].default or 0)
    if v != v or v in (float("inf"), float("-inf")):
        v = float(C.SCHEMA_BY_KEY[key].default or 0)
    return max(v, 0.0)


def _list(key: str) -> list:
    raw, _ = C.setting(key)
    items = raw if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip() for x in items if str(x).strip()]


def settings() -> dict:
    from . import ram
    reap = str(C.setting("ram.reap")[0] or "dry-run").lower()
    return {"minutes": max(1.0, _num("ram.watch_minutes")),
            "trim_used_pct": _num("ram.trim_used_pct"), "commit_hold_pct": _num("ram.commit_hold_pct"),
            "commit_floor": ram.commit_floor(),
            "trim_cooldown": _num("ram.trim_cooldown_minutes") * 60,
            "alert_cooldown": _num("ram.alert_cooldown_minutes") * 60,
            "trim_steps": [s for s in _list("ram.trim_steps") if s in TRIM_STEPS],
            "reap": reap if reap in ("off", "dry-run", "on") else "dry-run",
            "reap_names": [n.lower().removesuffix(".exe") for n in _list("ram.reap_names")],
            "reap_min_age": _num("ram.reap_min_age_minutes") * 60,
            "worktree_roots": _list("ram.worktree_roots"),
            "game_processes": [n.lower().removesuffix(".exe") for n in _list("ram.game_processes")],
            "log_keep": max(10, int(_num("ram.log_keep"))),
            "explain_margin": _num("ram.explain_margin_points"),
            "explain_large_gb": _num("ram.explain_large_gb"),
            "trim_overdue": _num("ram.trim_overdue_hours") * 3600,
            "history_minutes": _num("ram.history_minutes"), "history_keep_hours": _num("ram.history_keep_hours"),
            "growth_gb_per_hour": _num("ram.growth_alert_gb_per_hour"),
            "growth_share_pct": _num("ram.growth_alert_share_pct"),
            "burst_jump": _num("ram.burst_jump_points"), "burst_cooldown": _num("ram.burst_cooldown_minutes") * 60,
            "burst_groups": max(1, int(_num("ram.burst_groups"))), "burst_procs": max(1, int(_num("ram.burst_procs"))),
            "burst_keep": 200,
            "vm_read": str(C.setting("ram.vm_cpu")[0]).strip().lower() not in ("false", "0", "no", "off"),
            "vm_share": _num("game.vm_cpu_pct"),
            "vm_throttle": str(C.setting("game.vm_throttle_command")[0] or "").strip(),
            "vm_undo": str(C.setting("game.vm_undo_command")[0] or "").strip()}


# ---- where things live -----------------------------------------------------------------------------------
def folder() -> str:
    return os.path.join(C.gnomonkit_home(), "ram")


def path(name: str) -> str:
    return os.path.join(folder(), name)


def read_json(name: str):
    try:
        with open(path(name), encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_json(name: str, data) -> None:
    C.atomic_write(path(name), json.dumps(data, indent=1, default=str), mode=0o644)


def append_log(name: str, entry: dict, keep: int) -> None:
    """Append one JSON line; past 1.25 x keep lines, rewrite with the newest `keep`."""
    os.makedirs(folder(), exist_ok=True)
    p = path(name)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    try:
        with open(p, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return
    if len(lines) > keep * 1.25:
        C.atomic_write(p, "".join(lines[-keep:]), mode=0o644)


def read_log(name: str, last: int = 0) -> list:
    try:
        with open(path(name), encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    out = []
    for ln in lines[-last:] if last else lines:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


# ---- reading the machine (pure where it can be) ----------------------------------------------------------
def reading(mem: dict) -> dict:
    """Percentages from ram.memory(): used_pct (physical), commit_pct and commit_free, or {} with no numbers."""
    total = int(mem.get("total") or 0)
    if not total:
        return {}
    out = {"total": total, "free": int(mem.get("free") or 0)}
    out["used_pct"] = round(100.0 * (total - out["free"]) / total, 1)
    if mem.get("commit_limit"):
        lim, cfree = int(mem["commit_limit"]), int(mem.get("commit_free") or 0)
        out.update(commit_limit=lim, commit_free=cfree, commit_used=max(lim - cfree, 0),
                   commit_pct=round(100.0 * max(lim - cfree, 0) / lim, 1))
    return out


def over(r: dict, cfg: dict) -> list:
    """Why memory is over a threshold (one short reason each); [] when it is not."""
    why = []
    if not r:
        return why
    if cfg["trim_used_pct"] and r["used_pct"] >= cfg["trim_used_pct"]:
        why.append("physical memory %.0f%% in use (threshold %.0f%%)" % (r["used_pct"], cfg["trim_used_pct"]))
    if "commit_pct" in r:
        if cfg["commit_hold_pct"] and r["commit_pct"] >= cfg["commit_hold_pct"]:
            why.append("commit %.0f%% of its limit (threshold %.0f%%)" % (r["commit_pct"], cfg["commit_hold_pct"]))
        elif cfg["commit_floor"] and r["commit_free"] < cfg["commit_floor"]:
            why.append("free commit %.1f GB under the %.1f GB floor" % (r["commit_free"] / GB, cfg["commit_floor"] / GB))
    return why


def top_groups(procs: list, n: int = TOP) -> list:
    from . import ram
    gs = ram.groups(procs, top=10 ** 6)
    key = (lambda g: -g["private"]) if any(g["private"] for g in gs) else (lambda g: -g["bytes"])
    return [{"name": g["name"], "count": g["count"], "ws": g["bytes"], "private": g["private"]}
            for g in sorted(gs, key=key)[:n]]


def game_cfg(cfg: dict) -> dict:
    """The game-mode settings, with this pass's games list (the watch's own settings carry it)."""
    from . import _gamemode as G
    out = dict(cfg.get("game") or G.settings())
    out["game_processes"] = list(cfg.get("game_processes") or [])
    return out


def game_state(procs: list, cfg: dict, manual, now: float) -> dict:
    """{"on", "source"} from the sources alone, no linger and nothing written: game.json (until a time, or
    open-ended), a running game process, the full-screen and launcher probes."""
    from . import _gamemode as G
    try:
        src = G.source_now(game_cfg(cfg), G.Probe(), manual, now, procs)
    except Exception:  # noqa: BLE001 - "not playing" (see _gamemode.py, FAILURE DIRECTION)
        src = ""
    return {"on": bool(src), "source": src}


def _worktree_gone(cmd: str, roots: list, isdir=os.path.isdir) -> str:
    """The worktree folder this command line names, when that folder no longer exists; "" otherwise. A worktree
    is a folder directly under `.claude/worktrees/` or under one of `roots`."""
    for m in WORKTREE_MARK.finditer(cmd or ""):
        wt = cmd[:m.end()]
        start = max(wt.rfind('"', 0, m.start()), wt.rfind("'", 0, m.start()), wt.rfind(" ", 0, m.start()))
        wt = wt[start + 1:]
        if re.match(r"^[A-Za-z]:[\\/]", wt) and not isdir(wt):
            return wt
    low = (cmd or "").replace("/", "\\").lower()
    for root in roots:
        r = os.path.normpath(os.path.expanduser(root)).replace("/", "\\").rstrip("\\")
        i = low.find(r.lower() + "\\")
        if i < 0:
            continue
        rest = cmd.replace("/", "\\")[i + len(r) + 1:]
        name = re.split(r"[\\\"' ]", rest, maxsplit=1)[0]
        if name and not isdir(os.path.join(r, name)):
            return os.path.join(r, name)
    return ""


def reap_candidates(procs: list, cfg: dict, now: float, session: int | None = None, isdir=os.path.isdir) -> list:
    """Processes the watch may stop, each with its proof. All of: the name is on ram.reap_names and never one of
    NEVER_REAP; it is older than ram.reap_min_age_minutes; it runs in `session` (this user's desktop session)
    when sessions are known; and one proof holds:
      - "worktree gone": its command line names a worktree folder that no longer exists;
      - "parent gone": its parent process is gone (or the pid was reused by a newer process) and it is a helper
        by its command line (language or MCP server; see ram.orphans) or a test runner (flutter_tester).
    A shared MCP copy (`gnomonkit mcp serve`) is never a candidate."""
    from . import ram
    names = set(cfg["reap_names"]) - set(NEVER_REAP)
    by_pid = {p["pid"]: p for p in procs}
    out = []
    for p in procs:
        name = ram.base_name(p.get("name"))
        if name not in names:
            continue
        if session is not None and p.get("session") is not None and int(p["session"]) != int(session):
            continue
        age = now - _created_epoch(p.get("created"))
        if age < cfg["reap_min_age"]:
            continue
        cmd = p.get("cmd") or ""
        if ram.SHARED_SERVE.search(cmd):
            continue
        proof = ""
        gone = _worktree_gone(cmd, cfg["worktree_roots"], isdir)
        if gone:
            proof = "worktree gone: %s" % gone
        else:
            parent = by_pid.get(p.get("ppid"))
            orphan = p.get("ppid") not in (0, 4) and (parent is None or parent.get("created", 0) > p.get("created", 0))
            if orphan and (name == "flutter_tester" or ram.HELPER_PATTERNS.search(cmd)):
                proof = "parent gone (pid %s)" % p.get("ppid")
        if proof:
            out.append({"pid": p["pid"], "name": name, "bytes": p.get("bytes") or 0, "proof": proof,
                        "cmd": cmd[:200]})
    return out


def _created_epoch(created) -> float:
    """ram.processes() gives Windows FILETIME (100 ns since 1601) on Windows and epoch seconds elsewhere."""
    try:
        v = float(created or 0)
    except (TypeError, ValueError):
        return 0.0
    return v / 1e7 - 11644473600.0 if v > 1e15 else v


# ---- the decision ----------------------------------------------------------------------------------------
def plan(r: dict, cfg: dict, game: dict, prev: dict, now: float, elevated: bool) -> dict:
    """What this pass does, before doing it: {"trim": bool, "trim_why", "trim_skip"}. Pure."""
    prev = prev if isinstance(prev, dict) else {}
    if game.get("unknown"):
        # The game-mode reading failed: play may be going on, so nothing is trimmed (a trim empties the game's
        # memory too) until a pass reads it again.
        return {"trim": False, "trim_why": "", "trim_skip": "game mode could not be read this pass: no trim"}
    # The trim on entering game mode empties every process's memory, the game's included, so it runs only when
    # the game cannot be running yet: game mode was switched on by hand since the previous pass (game.json's
    # `since`, within one watch interval), and no other play signal is seen (`others`: a game on the games list
    # or in a game library, a full screen, a launcher's running game). Any other source is noticed after play
    # began, and a missing or old previous pass proves nothing about when the switch was made.
    prev_time = float(prev.get("time") or 0)
    since = float(game.get("manual_since") or 0)
    fresh = bool(since) and since >= prev_time and now - since <= max(cfg.get("minutes") or 0, 1) * 60 * 1.5
    entering_game = (game["on"] and not (prev.get("game") or {}).get("on") and game.get("source") == "manual"
                     and fresh and not game.get("others"))
    why = over(r, cfg)
    want = bool(entering_game) or (bool(why) and not game["on"]
                                   and any("physical" in w for w in why))
    out = {"trim": False, "trim_why": "entering game mode" if entering_game else "; ".join(why), "trim_skip": ""}
    if not want:
        return out
    if not cfg["trim_steps"]:
        out["trim_skip"] = "ram.trim_steps is empty"
    elif not elevated:
        out["trim_skip"] = "not elevated (the scheduled task trims; `gnomonkit ramwatch install`)"
    elif not entering_game and now - float(prev.get("last_trim") or 0) < cfg["trim_cooldown"]:
        out["trim_skip"] = "trimmed %d min ago (cooldown %d min)" % ((now - float(prev.get("last_trim") or 0)) // 60,
                                                                    cfg["trim_cooldown"] // 60)
    else:
        out["trim"] = True
    return out


def alert_due(still: list, trimmed: bool, skip: str, prev: dict, cfg: dict, now: float) -> bool:
    """Alert when memory is still over a threshold after this pass's trim, or when it is over and there is no trim
    to try (not elevated, no steps), and the last alert is older than the cooldown. A trim merely in its
    cooldown is not a failure yet: the next one may help."""
    if not still:
        return False
    if not trimmed and "cooldown" in (skip or ""):
        return False
    return now - float((prev or {}).get("last_alert") or 0) >= cfg["alert_cooldown"]


# ---- acting (each replaced in tests) ---------------------------------------------------------------------
def trim(steps: list) -> dict:
    """Run each memory-list command in turn: {step: "ok" | why not}. Needs an elevated token holding
    SeProfileSingleProcessPrivilege (and SeIncreaseQuotaPrivilege for working sets); both are enabled first."""
    if os.name != "nt":
        return {s: "Windows only" for s in steps}
    import ctypes
    from ctypes import wintypes
    adv, k32, nt = ctypes.windll.advapi32, ctypes.windll.kernel32, ctypes.windll.ntdll

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class TP(ctypes.Structure):
        _fields_ = [("Count", wintypes.DWORD), ("Luid", LUID), ("Attr", wintypes.DWORD)]

    tok = wintypes.HANDLE()
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(tok)):
        return {s: "the process token could not be opened" for s in steps}
    try:
        for priv in ("SeProfileSingleProcessPrivilege", "SeIncreaseQuotaPrivilege"):
            luid = LUID()
            if adv.LookupPrivilegeValueW(None, priv, ctypes.byref(luid)):
                tp = TP(1, luid, 0x2)
                adv.AdjustTokenPrivileges(tok, False, ctypes.byref(tp), 0, None, None)
    finally:
        k32.CloseHandle(tok)
    out = {}
    for s in steps:
        cmd = ctypes.c_int(TRIM_STEPS[s])
        st = nt.NtSetSystemInformation(80, ctypes.byref(cmd), ctypes.sizeof(cmd)) & 0xFFFFFFFF
        out[s] = "ok" if st == 0 else ("refused: not elevated" if st == 0xC0000061 else "status 0x%08X" % st)
    return out


def current_session() -> int | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        sid = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:  # noqa: BLE001 - unknown session: the session filter is skipped, the rest still holds
        pass
    return None


def alert_command() -> list | None:
    """The user's alert command: GNOMONKIT_DISPATCH_ALERT_COMMAND (a JSON list), else the profile's [dispatch]
    alert_command. The same route dispatch uses, so one setting sends every alert."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_ALERT_COMMAND") or "").strip()
    try:
        v = json.loads(raw) if raw else C.profile_value("dispatch.alert_command")
    except ValueError:
        return None
    return [str(x) for x in v] if isinstance(v, list) and v and all(isinstance(x, str) and x for x in v) else None


def send_alert(text: str) -> str:
    cmd = alert_command()
    if not cmd:
        return "no alert command set ([dispatch] alert_command): kept in ram/pressure.json and `dispatch.py list`"
    try:
        r = subprocess.run(cmd, input=text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return "the alert command could not run (%s)" % e.__class__.__name__
    return "alert sent" if r.returncode == 0 else "the alert command exited %d" % r.returncode


# ---- the explanation (read-only) ------------------------------------------------------------------------
def _no_trim_why(p: dict, still: list, game: dict, trim) -> str:
    """Why no trim ran this pass while memory is over a line."""
    if game["on"]:
        return "game mode: a trim would stutter the game"
    if trim and trim.get("skipped"):
        return str(trim["skipped"])
    if not any("physical" in w for w in still):
        return "only commit is over its line: a trim frees physical memory, not commit"
    return p.get("trim_skip") or "no trim was due"


def _trim_overdue(rec: dict, still: list, cfg: dict, now: float) -> str:
    """A line when memory has been over a line for a day (`ram.trim_overdue_hours`) with no trim in that time."""
    limit = float(cfg.get("trim_overdue") or 0)
    if not any("physical" in w for w in still) or not limit:
        return ""            # only commit over its line: a trim cannot help, so nothing is overdue
    since = max(float(rec.get("last_trim") or 0), float(rec.get("over_since") or now))
    if now - since < limit:
        return ""
    return ("Memory has been over a line for %d h with no trim in that time (%s). Last trim: %s." % (
        (now - float(rec.get("over_since") or now)) // 3600, rec.get("no_trim") or "none due",
        "never" if not rec.get("last_trim") else "%d h ago" % ((now - float(rec["last_trim"])) // 3600)))


def explain(r: dict, procs: list, cfg: dict, m, now: float, prev: dict, dry_run: bool = False):
    """The breakdown of why commit is high, or None when memory is not near a line and none was asked for.
    `ramwatch diagnose` asks by writing ram/why-request.json; the next pass answers it whatever the reading."""
    from . import _ramwhy
    req = read_json("why-request.json")
    asked = float(req.get("time") or 0) if isinstance(req, dict) else 0.0
    answered = float(prev.get("why_answered") or 0)
    if not (_ramwhy.should_explain(r, cfg) or asked > answered):
        return None
    b = collect_breakdown(r, procs, cfg, m, now)
    if not dry_run:
        write_json("why.json", b)
    return b


def collect_breakdown(r: dict, procs: list, cfg: dict, m, now: float) -> dict:
    """Read the pool, the VMs and (when something is large) the pool's top tags through `m`, then build the
    breakdown. Read-only; a part that cannot be read says so in the record instead of failing."""
    from . import _ramwhy
    pool = m.pool()
    large = float(cfg.get("explain_large_gb", 4) or 0) * GB
    unheld = max(int(r.get("commit_used") or 0) - sum(int(p.get("private") or 0) for p in procs), 0)
    big = bool(large) and (unheld >= large or ((pool or {}).get("paged", 0) + (pool or {}).get("nonpaged", 0)) >= large)
    tags, note = m.pool_tags() if big else (None, "")
    return _ramwhy.breakdown(r, procs, pool, m.vms(), tags, cfg, now, m.isdir, elevated=bool(m.elevated()),
                             tags_note=note or "")


def trend_pass(r: dict, procs: list, cfg: dict, m, now: float, rec: dict, dry_run: bool = False):
    """The active monitor's part of a pass: record a sample when `ram.history_minutes` have gone by, read the
    history back, find what grows fastest and who owns it. Returns {"summary", "alert", "analysis"} or None when
    history is off or too short to say anything. Read-only on the machine; a dry run writes nothing."""
    from . import _ramtrend as T
    every = float(cfg.get("history_minutes", 5) or 0) * 60
    if not every or not r:
        return None
    samples = [x for x in read_log("history.jsonl") if isinstance(x.get("t"), (int, float))]
    last = float(samples[-1]["t"]) if samples else 0.0
    if now - last >= every * 0.8:
        tags = None
        if m.elevated():
            tags, _note = m.pool_tags(T.KEEP_TAGS)
        s = T.make_sample(now, r, procs, m.pool(), tags, m.uptime())
        samples.append(s)
        rec["history_t"] = now
        if not dry_run:
            keep = max(int(float(cfg.get("history_keep_hours", 168) or 168) * 3600 / every), 12)
            append_log("history.jsonl", s, keep)
    owners = read_json("tag-owners.json")
    owners = owners if isinstance(owners, dict) else {}
    a = T.analyse(samples, now, owners)
    sus = a.get("suspect")
    tries = read_json("tag-owner-tries.json")
    tries = tries if isinstance(tries, dict) else {}
    if sus and sus["kind"] == "tag" and m.elevated() and T.owner_scan_due(sus["name"], owners, tries, now):
        found = m.tag_owner(sus["name"])
        if found is not None:                      # None: the scan ran out of its budget and resumes next pass
            owners[sus["name"]] = found
            tries[sus["name"]] = now
            if not dry_run:
                write_json("tag-owners.json", owners)
                write_json("tag-owner-tries.json", tries)
            a = T.analyse(samples, now, owners)
    summ = T.summary(a, now)
    return {"summary": summ, "analysis": a, "alert": T.growth_alert(a, cfg, now)} if summ or a.get("samples") else None


def burst_pass(r: dict, procs: list, cfg: dict, m, now: float, prev: dict, rec: dict, still: list,
               alerting: bool, dry_run: bool = False) -> None:
    """Record who the top growers are when memory is over a line, an alert goes out, or memory jumped since the
    last pass (see _ramburst). Sets rec["burst"] (the reason) and rec["last_burst"]; a dry run writes nothing."""
    from . import _ramburst as B
    before = (rec.get("trim") or {}).get("before") if (rec.get("trim") or {}).get("result") else None
    why = B.trigger(r, prev.get("reading") if isinstance(prev.get("reading"), dict) else None, still, alerting, cfg,
                    before)
    if not B.due(why, rec.get("last_burst") or 0, cfg, now):
        return
    names = {p["pid"]: p["name"] for p in procs}
    b = B.record(now, why, r, before, procs, cfg, m.claude_sessions(), m.queue_jobs(), m.gpu(names), m.scrub)
    rec["burst"] = why
    if not dry_run:
        rec["last_burst"] = now
        append_log("bursts.jsonl", b, max(20, int(cfg.get("burst_keep", 200) or 200)))


# ---- one pass --------------------------------------------------------------------------------------------
class Machine:
    """What a pass reads and does to the machine; tests pass a fake."""

    def memory(self):
        from . import ram
        return ram.memory()

    def processes(self):
        from . import ram
        return ram.processes()

    def vm_cpu(self):
        """The hypervisor's CPU figures (_vmcpu.read): one short read, or a "not measured" answer."""
        from . import _vmcpu
        return _vmcpu.read()

    def run_vm_command(self, args: list):
        """Run a configured VM throttle or undo command (a list of words, no shell) with a hard time limit
        (VM_COMMAND_TIMEOUT_S; killed, never waited on, past it): (exit code, last output). _vmcpu.TimedOut when
        it ran over."""
        from . import _vmcpu
        rc, text = _vmcpu.run_bounded(args, VM_COMMAND_TIMEOUT_S)
        return rc, text.strip()[-300:]

    def other_play(self, gcfg: dict, procs: list, now: float) -> str:
        """A play signal other than the hand switch ("" for none): a game on the games list or in a game library,
        a full-screen foreground app, a launcher's running game. A probe that fails counts as a signal ("probe
        failed"), so a trim is never made on a reading that could not be had."""
        from . import _gamemode as G
        if not procs:
            return "process list unavailable"   # the games-list and library probes would see nothing
        try:
            look = dict(gcfg, detect_load=False, detect_fullscreen=True, window_alone=True)
            return G.source_now(look, G.Probe(), None, now, procs, [])
        except Exception as e:  # noqa: BLE001
            return "probe failed (%s)" % e.__class__.__name__

    def elevated(self):
        return C.is_elevated()

    def session(self):
        return current_session()

    def trim(self, steps):
        return trim(steps)

    def kill(self, pid):
        from . import ram
        return ram.kill(pid, tree=False)

    def alert(self, text):
        return send_alert(text)

    # read-only collection for the explanation (see _ramwhy): none of these changes anything
    def pool(self):
        from . import _ramwhy
        return _ramwhy.pool_sizes()

    def pool_tags(self, n: int = 10):
        from . import _ramwhy
        return _ramwhy.pool_tags(n)

    def uptime(self):
        from . import _ramtrend
        return _ramtrend.uptime()

    def tag_owner(self, tag):
        """Drivers holding the tag, or None while the scan is unfinished (it resumes from a saved position)."""
        from . import _ramtrend
        prog = read_json("tag-owner-scan.json")
        prog = prog if isinstance(prog, dict) else {}
        st = prog.get(tag) if isinstance(prog.get(tag), dict) else {}
        found, nxt = _ramtrend.tag_owner_scan_step(tag, start=int(st.get("next") or 0),
                                                   found=list(st.get("found") or []))
        if nxt is None:
            prog.pop(tag, None)
        else:
            prog[tag] = {"next": nxt, "found": found}
        write_json("tag-owner-scan.json", prog)
        return found if nxt is None else None

    def vms(self):
        from . import _ramwhy
        return _ramwhy.vm_list()

    # read-only collection for the burst record (see _ramburst)
    def claude_sessions(self):
        from . import _ramburst
        return _ramburst.claude_sessions()

    def queue_jobs(self):
        from . import _ramburst
        return _ramburst.queue_jobs(C.gnomonkit_home())

    def gpu(self, names):
        from . import _ramburst
        return _ramburst.gpu_memory(names)

    def scrub(self, text):
        from . import _scrub
        return _scrub.scrub(text)

    def isdir(self, p):
        return os.path.isdir(p)


VM_FILE = "game-vm.json"
VM_LOCK = "game-vm.lock"
VM_COMMAND_TIMEOUT_S = 30        # one throttle or undo command: killed past this
VM_PASS_BUDGET_S = 90            # all of one pass's VM commands together: the rest wait for the next pass
VM_TICK_LOCK_WAIT_S = 5          # a pass does not wait long for a release in progress: it skips its VM part
VM_RELEASE_LOCK_WAIT_S = 240     # a release waits for a pass's VM part to finish


class VmLock:
    """An exclusive lock on ram/game-vm.lock (msvcrt on Windows, flock elsewhere), held by a pass's VM part and by
    `ramwatch game vm-release`, so the two never read and write game-vm.json at the same time. The system drops it
    when the holder dies. Raises TimeoutError when it cannot be had within `timeout` seconds."""

    def __init__(self, timeout: float):
        self.timeout, self.fh = timeout, None

    def __enter__(self):
        os.makedirs(folder(), exist_ok=True)
        self.fh = open(path(VM_LOCK), "a+b")
        end = time.monotonic() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > end:
                    self.fh.close()
                    raise TimeoutError("the VM cap lock is held by another process") from None
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.fh.close()


def _vm_args(template: str, vm: str) -> list:
    """The words of a configured VM command with {vm} put into each word (no shell, so a VM name cannot add
    one)."""
    import shlex
    words = shlex.split(template, posix=(os.name != "nt"))
    return [w.strip('"').replace("{vm}", vm) for w in words] if os.name == "nt" else [
        w.replace("{vm}", vm) for w in words]


def _undo_pending(st: dict) -> list:
    """The capped VMs whose stored undo a pass still runs: not those marked to CHECK (their undo is run by hand,
    then `vm-release --lifted`), which the status lists apart."""
    return sorted(n for n, r in st["applied"].items() if not (isinstance(r, dict) and r.get("verify")))


def _vm_state() -> dict:
    st = read_json(VM_FILE)
    st = st if isinstance(st, dict) else {}
    for k in ("found", "applied", "failed", "undo_failed"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    return st


def _vm_run(m, template: str, name: str, deadline: float):
    """(ok, detail) for one configured command, or None when this pass's time budget is spent."""
    if time.monotonic() > deadline:
        return None
    try:
        rc, tail = m.run_vm_command(_vm_args(template, name))
    except Exception as e:  # noqa: BLE001 - a command that cannot run, or ran over its limit, is a failure
        if e.__class__.__name__ == "TimedOut":
            return False, "did not finish: %s" % e        # it started: it may have done its work
        return False, "could not run: %s" % e.__class__.__name__
    return rc == 0, "exit %s %s" % (rc, tail)


def _vm_lift(st: dict, cfg: dict, m, now: float, deadline: float, dry_run: bool) -> tuple:
    """Run the undo for every applied cap: (lifted names, lines). A failed undo keeps the cap in `applied` and in
    `undo_failed`, and the next pass tries again."""
    lifted, lines = [], []
    for name in sorted(st["applied"]):
        rec = st["applied"][name] if isinstance(st["applied"][name], dict) else {}
        if rec.get("verify"):
            lines.append("%s: %s" % (name, rec["verify"]))
            continue                        # its undo ran; the user checks and clears it (vm-release --lifted)
        # The setting wins over the command stored with the cap, so a broken undo is mended by correcting
        # `game.vm_undo_command`; the stored one is used only when the setting is empty. When the two differ,
        # the record is kept after the current one succeeds: only the undo stored with the cap is known to lift it.
        stored, current = rec.get("undo") or "", cfg.get("vm_undo") or ""
        undo = current or stored
        changed = bool(stored and current and stored != current)
        if not undo:
            st["undo_failed"][name] = "no undo command is set (`game.vm_undo_command`): lift the cap by hand"
            lines.append("%s: %s" % (name, st["undo_failed"][name]))
            continue
        if dry_run:
            continue
        res = _vm_run(m, undo, name, deadline)
        if res is None:
            lines.append("%s: not tried this pass (time budget spent); tried again next pass" % name)
            continue
        ok, detail = res
        append_log("game-vm.jsonl", {"time": now, "vm": name, "action": "undo", "ok": ok, "detail": detail,
                                     "command": undo}, cfg.get("log_keep") or 500)
        if ok and changed:
            st["undo_failed"].pop(name, None)
            rec["verify"] = ("undo setting changed since the cap: ran `%s` (exit 0), the cap was applied with undo "
                             "`%s`; check the VM, then `gnomonkit ramwatch game vm-release --lifted %s`"
                             % (current, stored, name))
            st["applied"][name] = rec
            lines.append("%s: %s" % (name, rec["verify"]))
        elif ok:
            del st["applied"][name]
            st["undo_failed"].pop(name, None)
            lifted.append(name)
            lines.append("%s: cap lifted" % name)
        else:
            st["undo_failed"][name] = "%s (ran `%s`; correct `game.vm_undo_command` to change it)" % (detail, undo)
            lines.append("%s: undo failed: %s; still capped, tried again next pass" % (name, st["undo_failed"][name]))
    return lifted, lines


def vm_play_pass(vm, cfg: dict, game: dict, prev: dict, now: float, m, dry_run: bool) -> dict:
    """The VM part of a pass. When play starts (and while it lasts) a VM using more than `game.vm_cpu_pct` of the
    host is a finding that names it; if `game.vm_throttle_command` is set (and `game.vm_undo_command` too: a cap
    with no undo is refused) the cap is applied once per VM. When play ends (the same reading, linger included,
    that puts the queue's jobs back to normal) every cap is undone; a failed undo is tried again each pass and
    stays in the status. A failed game-mode reading changes nothing. Runs under VmLock; every command has a
    time limit and the pass's commands together a budget."""
    if dry_run:
        return _vm_pass_locked(vm, cfg, game, prev, now, m, True)
    try:
        with VmLock(VM_TICK_LOCK_WAIT_S):
            return _vm_pass_locked(vm, cfg, game, prev, now, m, False)
    except TimeoutError:
        st = _vm_state()
        return {"findings": [], "applied": [], "lifted": [], "skipped": "a VM cap release is running",
                "failed": ["%s: %s" % kv for kv in sorted(st["failed"].items())],
                "undo_failed": ["%s: %s" % kv for kv in sorted(st["undo_failed"].items())],
                "pending_release": _undo_pending(st), "found": sorted(st["found"]), "playing": game["on"]}


def _vm_pass_locked(vm, cfg: dict, game: dict, prev: dict, now: float, m, dry_run: bool) -> dict:
    st = _vm_state()
    before = json.dumps(st, sort_keys=True)
    deadline = time.monotonic() + VM_PASS_BUDGET_S
    out = {"findings": [], "applied": [], "lifted": [], "lines": [], "playing": game["on"]}
    was_on = bool((prev.get("game") or {}).get("on"))
    if game.get("unknown"):
        pass                                # no reading: no new cap, nothing lifted
    elif game["on"]:
        if not was_on:
            st["found"], st["failed"] = {}, {}   # a new play session: its VMs are found afresh
        for v in _vmcpu_heavy(vm, cfg):
            name = v["name"]
            if name in st["found"]:
                continue
            text = "play started while VM %s uses %.0f%% of the host CPU (limit %.0f%%)" % (
                name, v["cpu_pct"], cfg["vm_share"])
            if cfg.get("vm_throttle") and name not in st["applied"] and not dry_run:
                if not cfg.get("vm_undo"):
                    st["failed"][name] = ("no cap applied: `game.vm_undo_command` is empty, and a cap with no undo "
                                          "would stay on after play")
                    append_log("game-vm.jsonl", {"time": now, "vm": name, "action": "cap", "ok": False,
                                                 "detail": st["failed"][name], "text": text}, cfg["log_keep"])
                else:
                    if time.monotonic() > deadline:
                        continue            # budget spent: not found yet, so the next pass tries it
                    # Recorded before it runs: a pass killed while the command runs leaves a cap that may be
                    # on, and the record makes its undo run when play ends.
                    st["applied"][name] = {"time": now, "undo": cfg.get("vm_undo") or "", "unsure": True}
                    write_json(VM_FILE, st)
                    res = _vm_run(m, cfg["vm_throttle"], name, deadline + VM_COMMAND_TIMEOUT_S)
                    ok, detail = res
                    if not ok and not detail.startswith("did not finish"):
                        del st["applied"][name]     # it ran to the end and failed, or never started: no cap
                    append_log("game-vm.jsonl", {"time": now, "vm": name, "action": "cap", "ok": ok,
                                                 "detail": detail, "text": text}, cfg["log_keep"])
                    if ok:
                        st["applied"][name] = {"time": now, "undo": cfg.get("vm_undo") or ""}
                        st["failed"].pop(name, None)
                        out["applied"].append(name)
                    else:
                        st["failed"][name] = detail     # stopped part way: still recorded, so the undo runs
            elif not dry_run:
                append_log("game-vm.jsonl", {"time": now, "vm": name, "cpu_pct": v["cpu_pct"], "text": text},
                           cfg["log_keep"])
            st["found"][name] = {"time": now, "cpu_pct": v["cpu_pct"], "text": text}
            out["findings"].append(text)
            if not dry_run:
                write_json(VM_FILE, st)     # recorded at once: a pass killed later must not lose a cap it applied
    else:
        st["failed"] = {}                   # play ended: a failed cap is in the log, no longer in the status
        if st["applied"]:
            out["lifted"], out["lines"] = _vm_lift(st, cfg, m, now, deadline, dry_run)
    # A failed cap is not retried in this play session; it stays in the status until play starts again.
    out["failed"] = ["%s: %s" % kv for kv in sorted(st["failed"].items())]
    out["undo_failed"] = ["%s: %s" % kv for kv in sorted(st["undo_failed"].items()) if kv[0] in st["applied"]]
    out["verify"] = ["%s: %s" % (n, r["verify"]) for n, r in sorted(st["applied"].items())
                     if isinstance(r, dict) and r.get("verify")]
    out["pending_release"] = _undo_pending(st)
    out["found"] = sorted(st["found"])
    if not dry_run and json.dumps(st, sort_keys=True) != before:
        write_json(VM_FILE, st)
    return out


def _vmcpu_heavy(vm, cfg: dict) -> list:
    from . import _vmcpu
    return _vmcpu.heavy(vm, float(cfg.get("vm_share") or 0))


def vm_release(cfg: dict, m, now: float | None = None, lifted=None) -> list:
    """Undo every applied VM cap now (`ramwatch game vm-release`; a pass does the same once play ends): one line
    per VM. `lifted`: VM names the user checked and found uncapped (`--lifted NAME`): their records are dropped
    without running anything. Waits for a pass's VM part to finish (VmLock)."""
    now = time.time() if now is None else now
    try:
        with VmLock(VM_RELEASE_LOCK_WAIT_S):
            st = _vm_state()
            if lifted:
                lines = []
                for name in lifted:
                    rec = st["applied"].get(name)
                    if rec is None:
                        lines.append("%s: no cap is recorded" % name)
                    elif not (isinstance(rec, dict) and rec.get("verify")):
                        # only a record marked to CHECK is cleared on the user's word; an ordinary cap is undone
                        lines.append("%s: this cap is not marked to check: undo it with `gnomonkit ramwatch game "
                                     "vm-release`" % name)
                    else:
                        st["applied"].pop(name, None)
                        st["undo_failed"].pop(name, None)
                        append_log("game-vm.jsonl", {"time": now, "vm": name, "action": "cleared by the user"},
                                   cfg.get("log_keep") or 500)
                        lines.append("%s: cap record cleared (checked by the user)" % name)
                write_json(VM_FILE, st)
                return lines
            if not st["applied"]:
                return ["no VM cap is applied"]     # nothing changed: nothing written
            _, lines = _vm_lift(st, cfg, m, now, time.monotonic() + VM_PASS_BUDGET_S, False)
            write_json(VM_FILE, st)
            return lines
    except TimeoutError:
        return ["a memory-watch pass holds the VM caps; try again in a few minutes"]


def tick(cfg: dict | None = None, m: Machine | None = None, now: float | None = None, dry_run: bool = False) -> dict:
    """One pass. Returns the pressure record it wrote (dry run: would write)."""
    cfg = cfg or settings()
    m = m or Machine()
    now = time.time() if now is None else now
    prev = read_json("pressure.json") or {}
    procs = m.processes()
    r = reading(m.memory())
    from . import _gamemode as G
    g = G.evaluate(game_cfg(cfg), now=now, procs=procs, write=not dry_run, unload=True, sample="burst")
    if g.get("model_event") and not dry_run:
        append_log("game-models.jsonl", g["model_event"], cfg["log_keep"])   # what was unloaded, and who asked
    if g.get("error"):
        # A failed reading is "unknown", not "play ended": the previous pass's answer stands (the throttle stays,
        # nothing is trimmed, no cap is lifted) until a pass reads game mode again.
        was = bool((prev.get("game") or {}).get("on")) or bool(G.read_state().get("on"))
        game = {"on": was, "source": "unknown (the reading failed: %s)" % g["error"], "unknown": True}
    else:
        game = {"on": bool(g.get("on")), "source": g.get("source") or ""}
    if game["on"] and not game.get("unknown") and game["source"] == "manual" \
            and not (prev.get("game") or {}).get("on"):
        manual = read_json("game.json")
        game["manual_since"] = manual.get("since") if isinstance(manual, dict) else None
        game["others"] = m.other_play(game_cfg(cfg), procs, now)   # only on the pass that may trim on entry
    elevated = m.elevated()
    if not dry_run and not game.get("unknown"):
        try:                                # queue jobs follow play: below-normal while it lasts, normal after
            from . import jobqueue
            jobqueue.apply_game_priority(game["on"], procs=lambda: procs, refresh=game["on"])
        except Exception:  # noqa: BLE001 - the pass never fails on this
            pass
    sess = None
    if not dry_run and not game.get("unknown"):
        try:                                # and so does every process in an agent session's tree (#936)
            from . import _sessthrottle
            sess = _sessthrottle.apply(game["on"], procs=lambda: procs, now=now)
        except Exception as e:  # noqa: BLE001 - the pass never fails on this
            sess = {"error": e.__class__.__name__}
    p = plan(r, cfg, game, prev, now, elevated)
    rec = {"time": now, "reading": r, "game": game, "stale_after": cfg["minutes"] * 60 * STALE_FACTOR,
           "last_trim": prev.get("last_trim") or 0, "last_alert": prev.get("last_alert") or 0,
           "top": top_groups(procs), "trim": None, "reaped": [], "alert": prev.get("alert")}
    if sess is not None:
        rec["session_throttle"] = {k: sess.get(k) for k in ("held", "game_cores", "cores", "owed", "error")}
    rec["vm"] = None
    if cfg.get("vm_read"):
        try:                                # one short read of the hypervisor's own counters, never per thread
            rec["vm"] = m.vm_cpu()
        except Exception as e:  # noqa: BLE001 - the pass never fails on this: not measured, never zero
            rec["vm"] = {"measured": False, "reason": "the read failed (%s)" % e.__class__.__name__,
                         "total_pct": None, "vms": []}
    try:
        rec["vm_game"] = vm_play_pass(rec["vm"], cfg, game, prev, now, m, dry_run)
    except Exception as e:  # noqa: BLE001 - a throttle that fails must not stop pressure.json being written
        rec["vm_game"] = {"error": e.__class__.__name__}
    if p["trim"] and not dry_run:
        rec["trim"] = {"why": p["trim_why"], "result": m.trim(cfg["trim_steps"]), "before": r}
        rec["last_trim"] = now
        r = reading(m.memory())
        rec["trim"]["after"] = r
        rec["reading"] = r
    elif p["trim"] or p["trim_skip"]:
        rec["trim"] = {"why": p["trim_why"], "skipped": "dry run" if dry_run else p["trim_skip"]}
    # reap
    if cfg["reap"] != "off":
        for c in reap_candidates(procs, cfg, now, m.session(), m.isdir):
            act = "would stop" if (dry_run or cfg["reap"] == "dry-run") else None
            if act is None:
                why = m.kill(c["pid"])
                act = "stopped" if not why else "could not stop: %s" % why
            entry = dict(c, action=act, time=now)
            rec["reaped"].append(entry)
            if not dry_run:
                append_log("reap.jsonl", entry, cfg["log_keep"])
    still = over(r, cfg)
    rec["over"] = still
    # why no trim ran while over the line, and a trim that has not run for a day (goal: record, then report)
    rec["over_since"] = (prev.get("over_since") or now) if still else 0
    rec["no_trim"] = "" if (rec["trim"] and rec["trim"].get("result")) or not still else _no_trim_why(
        p, still, game, rec["trim"])
    rec["trim_overdue"] = _trim_overdue(rec, still, cfg, now)
    rec["last_overdue_alert"] = prev.get("last_overdue_alert") or 0
    try:
        rec["why"] = explain(r, procs, cfg, m, now, prev, dry_run)
    except Exception as e:  # noqa: BLE001 - the breakdown must never stop pressure.json being written
        rec["why"] = None
        rec["why_error"] = e.__class__.__name__
    rec["why_answered"] = now if rec["why"] and not dry_run else prev.get("why_answered") or 0
    rec["history_t"] = prev.get("history_t") or 0
    rec["last_growth_alert"] = prev.get("last_growth_alert") or 0
    rec["growth"], growth = None, None
    try:
        growth = trend_pass(r, procs, cfg, m, now, rec, dry_run)
        rec["growth"] = growth["summary"] if growth else None
    except Exception as e:  # noqa: BLE001 - the history must never fail the pass that holds heavy jobs
        rec["growth_error"] = e.__class__.__name__
    rec["hold"] = bool(still)               # game mode holds only window jobs, in the queue (jobqueue.py)
    rec["hold_why"] = "; ".join(still)
    trimmed = bool(rec["trim"] and rec["trim"].get("result"))
    if alert_due(still, trimmed, p["trim_skip"], prev, cfg, now) and not game["on"]:
        text = ("Memory is still over a threshold%s: %s. Top: %s. `gnomonkit ramwatch status` and "
                "`gnomonkit ramwatch diagnose` show more." % (
                    " after a trim" if trimmed else " and could not be trimmed (%s)" % p["trim_skip"],
                    "; ".join(still), ", ".join("%s %.1f GB" % (g["name"], (g["private"] or g["ws"]) / GB)
                                                for g in rec["top"][:4])))
        if rec["growth"]:
            text += " " + rec["growth"]["line"] + "."
        rec["alert"] = {"time": now, "text": text, "sent": "dry run" if dry_run else m.alert(text)}
        if not dry_run:
            rec["last_alert"] = now
    elif not still:
        rec["alert"] = None
    gtext = growth["alert"] if growth and not still and not game["on"] else ""
    if gtext and now - float(rec["last_growth_alert"]) >= cfg["alert_cooldown"]:
        rec["growth_alert"] = {"time": now, "text": gtext, "sent": "dry run" if dry_run else m.alert(gtext)}
        if not dry_run:
            rec["last_growth_alert"] = now
    if rec["growth"]:
        rec["growth"]["alert"] = bool(gtext)
    rec["last_burst"] = prev.get("last_burst") or 0
    alerting = bool((rec.get("alert") or {}).get("time") == now or rec.get("growth_alert"))
    try:
        burst_pass(r, procs, cfg, m, now, prev, rec, still, alerting, dry_run)
    except Exception as e:  # noqa: BLE001 - the burst record must never stop pressure.json being written
        rec["burst_error"] = e.__class__.__name__
    if (rec["trim_overdue"] and not game["on"]
            and now -float(rec["last_overdue_alert"]) >= max(cfg["alert_cooldown"], 24 * 3600)):
        sent = "dry run" if dry_run else m.alert(rec["trim_overdue"])
        rec["overdue_alert"] = {"time": now, "text": rec["trim_overdue"], "sent": sent}
        if not dry_run:
            rec["last_overdue_alert"] = now
    if not dry_run:
        write_json("pressure.json", rec)
        entry = {"time": now, "used_pct": r.get("used_pct"), "free": r.get("free"),
                 "commit_pct": r.get("commit_pct"), "commit_free": r.get("commit_free"),
                 "hold": rec["hold"], "game": game["on"],
                 "trim": bool(trimmed), "reaped": len(rec["reaped"]),
                 "top": [[g["name"], g["private"] or g["ws"]] for g in rec["top"][:5]]}
        if trimmed:                       # the reading that made the trim run: without it the log shows only after
            before = rec["trim"].get("before") or {}
            entry["before_trim"] = {"used_pct": before.get("used_pct"), "commit_pct": before.get("commit_pct")}
        if isinstance(rec.get("vm"), dict):      # VM CPU in the history: "not measured" is kept as such, never 0
            vm = rec["vm"]
            entry["vm"] = ({"total": vm.get("total_pct"), "vms": [[v["name"], v["cpu_pct"]] for v in vm["vms"][:5]]}
                           if vm.get("measured") else "not measured")
        if rec.get("burst"):
            entry["burst"] = True
        append_log("watch.jsonl", entry, cfg["log_keep"])
    return rec


# ---- the signal other readers use ------------------------------------------------------------------------
def hold(now: float | None = None) -> str:
    """Why heavy jobs hold now (one line), or "" for no hold or a stale or missing signal."""
    rec = read_json("pressure.json")
    if not isinstance(rec, dict) or not rec.get("hold"):
        return ""
    now = time.time() if now is None else now
    try:
        if now - float(rec.get("time") or 0) > float(rec.get("stale_after") or 900):
            return ""
    except (TypeError, ValueError):
        return ""
    return str(rec.get("hold_why") or "memory over a threshold")


def is_game_hold(reason: str) -> bool:
    return reason.startswith("game mode")


# ---- the scheduled task (Windows) ------------------------------------------------------------------------
def task_xml(minutes: int, py: str, script: str) -> str:
    """Every `minutes` from logon, elevated (highest available), windowless, one at a time, at most 10 minutes
    a run. Runs only while the user is logged on, in their desktop session."""
    from xml.sax.saxutils import escape
    user = "%s\\%s" % (os.environ.get("USERDOMAIN") or ".", os.environ.get("USERNAME") or "")
    start = time.strftime("%Y-%m-%dT%H:%M:%S")
    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>%(desc)s</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Repetition><Interval>PT%(m)dM</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition><Enabled>true</Enabled><UserId>%(user)s</UserId></LogonTrigger>
    <TimeTrigger><Repetition><Interval>PT%(m)dM</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition><StartBoundary>%(start)s</StartBoundary><Enabled>true</Enabled></TimeTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>%(user)s</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>%(py)s</Command><Arguments>%(args)s</Arguments></Exec></Actions>
</Task>
""" % {"desc": escape("Gnomonkit: the memory watch (samples, trims and holds heavy jobs; gnomonkit ramwatch)"),
       "user": escape(user), "m": max(1, int(minutes)), "start": start, "py": escape(py),
       "args": escape('"%s" ramwatch tick' % script)}


def _schtasks(args: list, run=subprocess.run):
    return run(["schtasks", *args], capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)


def task_installed(run=subprocess.run) -> bool:
    if os.name != "nt":
        return False
    try:
        return _schtasks(["/Query", "/TN", TASK_NAME], run).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _elevated_schtasks(args: list, run=subprocess.run) -> int:
    """Run schtasks with administrator rights (directly when elevated, else through one UAC prompt) and print
    what schtasks said when it failed: its window is hidden, so this is the only place its error shows."""
    rc, text = C.run_elevated(["schtasks", *args], run)
    if rc != 0 and text:
        print("schtasks said: %s" % text)
    return rc


def install(remove: bool, run=subprocess.run) -> int:
    if os.name != "nt":
        print("The memory watch's scheduled task is Windows only. Elsewhere run `%s` from cron every few "
              "minutes; trimming is not done off Windows." % C.command_line("ramwatch", "tick"))
        return 2
    C.require_tty("yes", "%s the elevated scheduled task '%s'? Windows asks for administrator rights once. "
                         "Type yes: " % ("Remove" if remove else "Register", TASK_NAME))
    if remove:
        rc = _elevated_schtasks(["/Delete", "/F", "/TN", TASK_NAME], run)
        print("removed" if rc == 0 else "schtasks exited %d; nothing removed" % rc)
        return 0 if rc == 0 else 1
    from . import mcp
    os.makedirs(folder(), exist_ok=True)           # made by this (normal) user, so every session can read it
    xml = path("task.xml")
    with open(xml, "w", encoding="utf-16") as fh:   # Task Scheduler reads UTF-16 XML
        fh.write(task_xml(int(settings()["minutes"]), mcp.task_python(), mcp.stable_script()))
    rc = _elevated_schtasks(["/Create", "/F", "/TN", TASK_NAME, "/XML", xml], run)
    if rc != 0 or not task_installed(run):
        print("The task was not registered (schtasks exited %d, or the administrator prompt was declined; "
              "schtasks' own message, if any, is above). Nothing else changed." % rc)
        return 1
    _schtasks(["/Run", "/TN", TASK_NAME], run)
    print("Registered '%s': every %d minutes from logon, elevated. First pass started; "
          "`%s` shows it." % (TASK_NAME, int(settings()["minutes"]), C.command_line("ramwatch", "status")))
    return 0


# ---- commands --------------------------------------------------------------------------------------------
def _gb(n) -> str:
    return "%.1f GB" % ((n or 0) / GB)


def _since(seconds: float) -> str:
    s = max(float(seconds), 0.0)
    return "%d h" % (s // 3600) if s >= 2 * 3600 else "%d min" % (s // 60)


def game_line(now: float | None = None, game_rec=None, waiting=None) -> str:
    """"game mode: on (full screen: example) for 5 min; 2 window jobs held until play ends" / "game mode: off"."""
    from . import _gamemode as G
    g = G.read_state() if game_rec is None else game_rec
    if waiting is None:
        try:
            from . import jobqueue
            waiting = jobqueue.snapshot(now)["waiting"]
        except Exception:  # noqa: BLE001 - the count is a courtesy
            waiting = []
    held = [j for j in waiting if j.get("game_held")]
    out = "game mode: %s" % G.describe(g, now)
    if g.get("on") or held:
        out += "; %d window job%s held until play ends" % (len(held), "" if len(held) == 1 else "s")
    if g.get("on"):
        cpu = str(C.setting("game.local_models")[0] or "").strip().lower() == "cpu"
        out += ("; local models: %s; %s" % (
            "the judge, orchestrator model, release summary and release check run on the CPU only, the wake "
            "digest agent is skipped" if cpu else
            "the wake digest agent, judge, orchestrator model, release summary and release check are skipped",
            gpu_state(g, now)))
    return out


def gpu_state(g: dict, now: float | None = None) -> str:
    """What the local model server holds on the GPU, as last checked by the memory watch (#855). "None is loaded"
    is said only after a /api/ps read during this spell showed nothing left on the GPU."""
    now = time.time() if now is None else now
    from . import _gamemode as G
    try:
        gs = G.settings()
    except Exception:  # noqa: BLE001 - a settings file that cannot be read: the defaults
        gs = G.defaults()
    if not gs.get("unload_models", True):
        return "loaded models are not unloaded (`game.unload_models` is off)"
    if not str(gs.get("model_server") or "").strip():
        return "no model server is set (`game.model_server`), so none is checked"
    try:
        checked = float(g.get("models_checked"))
    except (TypeError, ValueError):
        checked = None
    try:
        since = float(g.get("since") or 0)
    except (TypeError, ValueError):
        since = 0.0
    if g.get("server_answered") is False:
        return ("the model server at %s does not answer, so what it holds on the GPU is not known (each memory "
                "reading tries again)" % gs.get("model_server"))
    if checked is None or checked < since:
        return "the GPU is not checked yet (the next memory reading reads the model server and unloads what it holds)"
    ago = "checked %s ago" % _since(now - checked)
    left = list(g.get("models_left") or [])
    if left:
        return "still on the GPU: %s (%s; unloading again on the next reading)" % (", ".join(left), ago)
    back = [e for e in g.get("model_events") or [] if e.get("kind") == "came back" and float(e.get("time") or 0) >= since]
    extra = ""
    if back:
        by = sorted({b for e in back for b in e.get("by") or []})
        extra = "; %d model load%s during play %s unloaded again%s" % (
            len(back), "" if len(back) == 1 else "s", "was" if len(back) == 1 else "were",
            ", asked for by %s" % ", ".join(by) if by else "")
    return "none is loaded on the GPU (model server %s)%s" % (ago, extra)


def status_lines(rec, now: float | None = None, game_file=None, installed: bool | None = None,
                 game_rec=None, waiting=None) -> list:
    now = time.time() if now is None else now
    out = []
    if installed is not None:
        out.append("scheduled task: %s" % ("installed" if installed else
                                           "not installed (`gnomonkit ramwatch install`, run yourself)"))
    if not isinstance(rec, dict):
        return out + ["no reading yet: the watch has not run (`gnomonkit ramwatch tick --dry-run` tries one)"]
    age = now - float(rec.get("time") or 0)
    r = rec.get("reading") or {}
    stale = age > float(rec.get("stale_after") or 900)
    out.append("last reading %d min ago%s" % (age // 60, " (STALE: is the task running?)" if stale else ""))
    if r:
        line = "physical %.0f%% in use, %s free of %s" % (r.get("used_pct", 0), _gb(r.get("free")), _gb(r.get("total")))
        if "commit_pct" in r:
            line += "; commit %.0f%%, %s free of %s" % (r["commit_pct"], _gb(r["commit_free"]), _gb(r["commit_limit"]))
        out.append(line)
    out.append("heavy jobs: %s" % (("HOLD: " + rec.get("hold_why", "")) if rec.get("hold") and not stale else "go"))
    out.append(game_line(now, game_rec, waiting))
    from . import _vmcpu
    out.append(_vmcpu.line(rec.get("vm")))
    g = rec.get("game") or {}
    if g.get("unknown"):
        out.append("game mode reading FAILED this pass (%s): the last reading stands, the throttle stays on" %
                   g.get("source"))
    try:
        from . import jobqueue
        low = jobqueue.lowered_summary()
        if low:
            out.append(low)
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import _sessthrottle
        line = _sessthrottle.summary()
        if line:
            out.append(line)
    except Exception:  # noqa: BLE001
        pass
    st = rec.get("session_throttle") or {}
    if st.get("error"):
        out.append("session throttle: this pass changed nothing (%s)" % st["error"])
    vg = rec.get("vm_game") or {}
    if vg.get("error"):
        out.append("VM caps: this pass's VM part failed (%s)" % vg["error"])
        try:
            from . import jobqueue
            if jobqueue.vm_caps():
                out.append("VM cap applied to %s (from the cap record)" % ", ".join(jobqueue.vm_caps()))
        except Exception:  # noqa: BLE001
            pass
    for text in vg.get("findings") or []:
        out.append("FINDING: " + text)
    for text in vg.get("failed") or []:
        out.append("VM throttle failed: " + text)
    for text in vg.get("undo_failed") or []:
        out.append("VM cap NOT lifted: " + text)
    for text in vg.get("verify") or []:
        out.append("VM cap to CHECK: " + text)
    if vg.get("lifted"):
        out.append("VM cap lifted (play ended): %s" % ", ".join(vg["lifted"]))
    if vg.get("skipped"):
        out.append("VM caps not checked this pass: %s" % vg["skipped"])
    if vg.get("pending_release"):
        out.append("VM cap applied to %s: %s (or now: `gnomonkit ramwatch game vm-release`)" % (
            ", ".join(vg["pending_release"]),
            "lifted when play ends" if vg.get("playing") else "play has ended; the undo is tried again each pass"))
    t = rec.get("trim")
    if t:
        out.append("trim: %s" % (("done (%s)" % ", ".join("%s %s" % kv for kv in t["result"].items()))
                                 if t.get("result") else "skipped: %s" % t.get("skipped")))
    if rec.get("last_trim"):
        out.append("last trim %s ago" % _since(now - float(rec["last_trim"])))
    elif rec.get("over"):
        out.append("last trim: none recorded")
    if rec.get("no_trim"):
        out.append("no trim this pass: %s" % rec["no_trim"])
    if rec.get("trim_overdue"):
        out.append("OVERDUE: %s" % rec["trim_overdue"])
    if rec.get("growth_error"):
        out.append("memory history could not be read (%s): growth is not shown" % rec["growth_error"])
    if rec.get("why_error"):
        out.append("the memory breakdown failed this pass (%s)" % rec["why_error"])
    if isinstance(rec.get("growth"), dict) and rec["growth"].get("line"):
        out.append(rec["growth"]["line"] + ("  [ALERT: past the growth line]" if rec["growth"].get("alert") else ""))
    if isinstance(rec.get("why"), dict):
        from . import _ramwhy
        out.extend(_ramwhy.cause_lines(rec["why"]))
    for c in rec.get("reaped") or []:
        out.append("reap: %s %s %d (%s, %s)" % (c["action"], c["name"], c["pid"], _gb(c["bytes"]), c["proof"]))
    if rec.get("alert"):
        out.append("alert: %s (%s)" % (rec["alert"]["text"], rec["alert"].get("sent")))
    top = rec.get("top") or []
    if top:
        out.append("top: " + ", ".join("%s x%d %s" % (g["name"], g["count"], _gb(g["private"] or g["ws"]))
                                       for g in top[:6]))
    return out


def cmd_tick(args) -> int:
    try:
        rec = tick(dry_run=args.dry_run)
    except Exception:  # noqa: BLE001 - pythonw drops stderr: a failed pass must leave a trace
        os.makedirs(folder(), exist_ok=True)
        with open(path("watch-errors.log"), "a", encoding="utf-8") as fh:
            fh.write("%s\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), traceback.format_exc()))
        raise
    if args.json:
        print(json.dumps(rec, indent=1, default=str))
    elif sys.stdout is not None:
        print("\n".join(status_lines(rec)))
        if args.dry_run:
            print("Dry run: nothing trimmed, stopped, alerted or written.")
    return 0


def cmd_status(args) -> int:
    rec = read_json("pressure.json")
    if args.json:
        from . import _gamemode as G
        print(json.dumps({"pressure": rec, "game": read_json("game.json"), "game_state": G.evaluate(),
                          "installed": task_installed()},
                         indent=1, default=str))
        return 0
    print("\n".join(status_lines(rec, installed=task_installed())))
    return 0


def cmd_history(args) -> int:
    """Print the memory trend from the rolling history: what grew, how fast, since when, and its owner."""
    from . import _ramtrend as T
    now = time.time()
    samples = [x for x in read_log("history.jsonl") if isinstance(x.get("t"), (int, float))]
    hours = float(getattr(args, "hours", 0) or 0)
    if hours:
        samples = [s for s in samples if s["t"] >= now - hours * 3600]
    owners = read_json("tag-owners.json")
    a = T.analyse(samples, now, owners if isinstance(owners, dict) else {})
    if getattr(args, "json", False):
        print(json.dumps(a, indent=1, default=str))
    else:
        print("\n".join(T.history_lines(a, now)))
    return 0


def cmd_bursts(args) -> int:
    """Print the newest burst records: who the top growers were when memory jumped, went over a line or alerted."""
    from . import _ramburst as B
    recs = read_log("bursts.jsonl", last=max(1, int(getattr(args, "last", 3) or 3)))
    if getattr(args, "json", False):
        print(json.dumps(recs, indent=1, default=str))
        return 0
    if not recs:
        print("no burst recorded yet (ram/bursts.jsonl): the watch records one when memory jumps, goes over a "
              "line or alerts")
        return 0
    for rec in recs:
        print("\n".join(B.lines(rec)))
    return 0


def cmd_game(args) -> int:
    now = time.time()
    from . import _gamemode as G
    if args.state == "status":
        G.evaluate(game_cfg(settings()), now=now)
        print(game_line(now))
        return 0
    if args.state == "vm-release":      # lifts every VM cap now; a pass does the same once play ends
        print("\n".join(vm_release(settings(), Machine(), lifted=getattr(args, "lifted", None))))
        return 0
    if args.state == "off":
        try:
            os.remove(path("game.json"))
        except FileNotFoundError:
            pass
        G.end_now(now)
        try:                                # put the queue's lowered processes back now, task installed or not
            from . import jobqueue
            jobqueue.apply_game_priority(False)
        except Exception:  # noqa: BLE001
            pass
        try:                                # and the agent sessions' processes (#936)
            from . import _sessthrottle
            _sessthrottle.apply(False)
        except Exception:  # noqa: BLE001
            pass
        print("game mode off: held window jobs start in their turn. (A game still on screen or on the games "
              "list turns it on again.)")
        _refresh_now()
        return 0
    until = now + args.hours * 3600 if args.hours else None
    write_json("game.json", {"on": True, "since": now, "until": until})
    cfg = settings()
    g = G.evaluate(game_cfg(cfg), now=now, unload=True)
    if g.get("model_event"):
        append_log("game-models.jsonl", g["model_event"], cfg["log_keep"])
    print("game mode on%s: jobs that show a window wait; the rest run at below-normal priority." % (
        " for %.1f h" % args.hours if args.hours else " until `gnomonkit ramwatch game off`"))
    print(_refresh_now())
    return 0


def _refresh_now() -> str:
    """Ask the elevated task to run a pass now (no prompt: the task is the user's own), so game mode trims at
    once and the hold signal updates. Without the task: write the signal from here, untrimmed."""
    if task_installed():
        r = _schtasks(["/Run", "/TN", TASK_NAME])
        if r.returncode == 0:
            return "The watch task is running a pass now (it trims on entering game mode)."
    try:
        tick()
    except Exception as e:  # noqa: BLE001 - game.json is written; the next pass picks it up
        return "The hold is recorded; the pass to apply it failed (%s)." % e.__class__.__name__
    return ("No trim: the elevated watch task is not installed (`gnomonkit ramwatch install`). The hold is in "
            "place.")


def diagnose_script() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "_ram_diagnose.ps1")


def ask_task_for_breakdown(wait: float = 90.0, run=subprocess.run, sleep=time.sleep, clock=time.time):
    """Ask the elevated watch task for a fresh breakdown: write ram/why-request.json, start the task, wait for
    ram/why.json to be newer than the request. (breakdown, "") on success, (None, why not) otherwise. Nothing here
    needs administrator rights: the task is the user's own and runs elevated by itself."""
    if os.name != "nt":
        return None, "the elevated watch task is Windows only"
    if not task_installed(run):
        return None, "the elevated watch task is not installed (`gnomonkit ramwatch install`, run yourself)"
    asked = clock()
    write_json("why-request.json", {"time": asked})
    try:
        r = _schtasks(["/Run", "/TN", TASK_NAME], run)
    except (OSError, subprocess.SubprocessError) as e:
        return None, "the task could not be started (%s)" % e.__class__.__name__
    if r.returncode != 0:
        return None, "the task could not be started (schtasks exited %d)" % r.returncode
    deadline = asked + wait
    while True:
        b = read_json("why.json")
        if isinstance(b, dict) and float(b.get("time") or 0) >= asked:
            return b, ""
        if clock() >= deadline:
            return None, "the task did not answer within %d s (a pass may already be running; try again)" % wait
        sleep(2.0)


def cmd_diagnose(args) -> int:
    """Print why commit is high. The elevated task does the reading: this asks it for a fresh breakdown and prints
    it, with no paste. Without the task (or when it does not answer) it prints what a normal shell can read and
    the one elevated command as the fallback."""
    from . import _ramwhy
    if not getattr(args, "elevated_command", False):
        b, why = ask_task_for_breakdown(float(getattr(args, "wait", 90)))
        if b is None:
            try:
                m, now = Machine(), time.time()
                r = reading(m.memory())
                b = collect_breakdown(r, m.processes(), settings(), m, now) if r else None
            except Exception as e:  # noqa: BLE001 - the fallback below still runs
                b, why = None, "%s; a local read failed too (%s)" % (why, e.__class__.__name__)
            print("%s. What this shell can read follows; kernel pool tags and virtual machines need the task."
                  % why.rstrip("."))
        if b:
            if getattr(args, "json", False):
                print(json.dumps(b, indent=1, default=str))
            else:
                print("\n".join(_ramwhy.cause_lines(b, full=True)))
            if b.get("elevated") or not why:
                return 0
    import shutil
    os.makedirs(folder(), exist_ok=True)
    dest = path("diagnose.ps1")
    shutil.copyfile(diagnose_script(), dest)
    if C.is_elevated() and C.is_terminal(sys.stdin, sys.stdout):
        return subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", dest])
    print("Fallback, read-only: it changes nothing. Paste this into a PowerShell window; Windows asks for "
          "administrator rights once, and the report is saved to %s:" % folder())
    print("  Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%s\"'"
          % dest)
    return 0


def register(sub) -> None:
    p = sub.add_parser("ramwatch", help="the memory watch: samples, trims, holds heavy jobs, shows game mode",
                       description=__doc__.split("\n\n")[0])
    s = p.add_subparsers(dest="ramwatch_cmd", metavar="<tick|status|history|bursts|install|game|diagnose>")
    q = s.add_parser("tick", help="one pass (the scheduled task runs this)")
    q.add_argument("--dry-run", action="store_true", help="act on nothing; say what a pass would do")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_tick)
    q = s.add_parser("status", help="the latest reading, the hold, game mode, trims and alerts")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_status)
    q = s.add_parser("history", help="the memory trend: what grows fastest, its rate, since when, its owner")
    q.add_argument("--hours", type=float, default=0, help="only the samples of the last N hours")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_history)
    q = s.add_parser("bursts", help="who the top growers were at the last jumps, alerts and passes over a line")
    q.add_argument("--last", type=int, default=3, help="how many records, newest last")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_bursts)
    q = s.add_parser("install", help="register the elevated scheduled task (run it yourself)")
    q.add_argument("--remove", action="store_true")
    q.set_defaults(func=lambda a: install(a.remove))
    q = s.add_parser("game", help="game mode by hand: window jobs wait, the rest run low; trim once")
    q.add_argument("state", choices=("on", "off", "status", "vm-release"))
    q.add_argument("--hours", type=float, default=0, help="with on: end by itself after this many hours")
    q.add_argument("--lifted", action="append", metavar="VM", help="with vm-release: the cap on this VM was "
                   "checked and is off; drop its record without running anything (after a changed undo setting)")
    q.set_defaults(func=cmd_game)
    q = s.add_parser("diagnose", help="why commit is high: a fresh breakdown from the elevated task (no paste)")
    q.add_argument("--json", action="store_true")
    q.add_argument("--wait", type=int, default=90, help="seconds to wait for the task's answer")
    q.add_argument("--elevated-command", action="store_true",
                   help="only print the command that runs the diagnostic by hand, elevated")
    q.set_defaults(func=cmd_diagnose)
    p.set_defaults(func=cmd_status, json=False)
