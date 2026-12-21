"""The game throttle for agent sessions' own processes (#936, follows #752).

The heavy-job queue lowers the commands it starts (jobqueue.apply_game_priority). An agent session also starts
processes the queue never sees: language servers, analysis servers, MCP helpers, code generators, compilers and
test runners run straight. While game mode is on, every pass of the memory watch (and `ramwatch game off`) calls
apply(): every process in an agent session's tree that is not protected drops to below-normal CPU and low I/O
priority and is kept off the logical processors left to the game; processes that started since the last pass
are picked up on the next one. When play ends the same call puts back exactly what it changed.

Selection is by ancestry, never by a list of tool names: a session root is a process Claude Code records as a
session (<config>/sessions/<pid>.json, checked against its recorded start so a reused pid is not taken), plus
any process named in `game.session_names` (for agent tools that keep no such record). Everything below a root
is in its tree, and every pass (playing or not) remembers the tree's members, so a process whose parent was a
member and has exited (a server whose launcher shim ended, a helper cut off when the process between it and the
session ended) stays in, while a session runs. Only a parent some pass saw counts: a shim that starts a
server and exits between two passes leaves nothing that ties the server to a session, and that server is not
taken. Never touched: the game list and everything below it, and the foreground app and any process named in
`game.throttle_never` (launchers and stream hosts among them), each with everything below it unless a session
runs below it (the terminal hosting a session may have the focus; a desktop shell or service host may start
one), so a game a session started keeps its own processes untouched once it has the focus. A held process that becomes one of these during play is put back
at once. Nothing is ever stopped or suspended: only the priority class, the I/O priority and the processor
affinity change. Only a process at normal priority is lowered; the cores are narrowed for every one.

The record (ram/session-throttle.json) keeps, per process, its start time, the priority it had and whether it
was lowered here, and its affinity before and after; a restore puts back only a process that is still the one
recorded (same pid, same start time), its priority only while it is still the lowered one, and an affinity only
while it is still the one set here. A process that started during this play below a lowered parent at exactly
the lowered priority inherited it: it is recorded with its parent's values and restored the same way; one at
any other priority chose it and keeps it (one that chose exactly the lowered priority cannot be told apart from
an inherited one, on Windows, and is put back to normal). A restore the system refused stays in the record for
the next pass, and a call that fails for one process never loses what the pass changed for the others.
A failed process list changes nothing.
"""
from __future__ import annotations

import json
import os
import time

from . import _common as C

STATE_V = 1
RECORD = "session-throttle.json"
ROOT_START_SLACK_S = 120          # a session record is written after its process starts; a later start is reuse


# ---- settings ----------------------------------------------------------------------------------------------
def settings() -> dict:
    def get(key, default):
        try:
            v = C.setting(key)[0]
        except Exception:  # noqa: BLE001 - an unreadable setting falls back to its schema default
            v = getattr(C.SCHEMA_BY_KEY.get(key), "default", None)
        return default if v is None else v
    on = str(get("game.session_throttle", True)).strip().lower() not in ("false", "0", "no", "off")
    try:
        cores = int(float(get("game.cores_for_game", -1)))
    except (TypeError, ValueError):
        cores = -1
    return {"on": on, "cores_for_game": cores,
            "session_names": _names(get("game.session_names", []) or []),
            "never": _names(get("game.throttle_never", []) or [])}


def _names(items) -> list:
    if isinstance(items, str):
        items = [x for x in items.replace(";", ",").split(",")]
    out = []
    for x in items or []:
        n = os.path.basename(str(x or "").strip()).lower()
        if n.endswith(".exe"):
            n = n[:-4]
        if n:
            out.append(n)
    return out


def cpu_count() -> int:
    try:
        return max(1, int(os.cpu_count() or 1))
    except (TypeError, ValueError):
        return 1


def game_cores(setting: int, n: int) -> int:
    """How many logical processors the game keeps to itself: `setting` when 0 or more (0 = priority only), else
    a quarter of them rounded up to an even count (a core and its sibling thread), at least 2. Sessions always
    keep at least 2, so on a machine with fewer than 4 nothing is left to the game."""
    want = setting if setting >= 0 else max(2, -(-n // 4) + (-(-n // 4)) % 2)
    if n - want < 2:
        want = max(0, n - 2)
    return max(0, min(want, n))


def allowed_mask(sys_mask: int, keep: int) -> int:
    """The affinity a session process may use: the system's processors without the lowest `keep` of them. 0 when
    nothing would be left (the affinity is then not changed)."""
    if keep <= 0 or not sys_mask:
        return 0
    bits, left = sys_mask, keep
    game = 0
    i = 0
    while left and bits >> i:
        if (bits >> i) & 1:
            game |= 1 << i
            left -= 1
        i += 1
    rest = sys_mask & ~game
    return rest if rest else 0


# ---- the machine: replaced in tests -------------------------------------------------------------------------
NORMAL_CLASS = 0x00000020 if os.name == "nt" else 0      # Windows priority class, elsewhere the nice value
LOWERED_CLASS = 0x00004000 if os.name == "nt" else 10    # what jobqueue.set_priority(pid, True) sets


class Ops:
    """The calls that read or change a process. Tests pass a fake. With the live probes off
    (GNOMONKIT_GAME_PROBE=off, which the test suite sets) this one finds no session and changes no process, so a
    pass run on a made-up process list can never reach a real process that happens to have one of its pids."""

    NORMAL, LOWERED = NORMAL_CLASS, LOWERED_CLASS

    @staticmethod
    def _live() -> bool:
        from . import _gamemode as G
        return not G.probes_off()

    def processes(self) -> list:
        from . import ram
        return ram.processes()

    def sessions(self) -> dict:
        return claude_sessions() if self._live() else {}

    def foreground(self):
        """The pid owning the foreground window, or None."""
        from . import jobqueue
        return jobqueue.foreground_pid()

    def protected(self, plist: list, fg=None) -> set:
        """`fg`: the foreground pid already read this pass (0: none)."""
        from . import jobqueue
        return set(jobqueue.protected_pids(plist, fg=fg))

    def priority(self, pid: int):
        """The process's priority class now (nice value off Windows), or None when it cannot be read."""
        return get_priority(pid)

    def set_low(self, pid: int, low: bool) -> bool:
        """Below normal (and low I/O) or back to normal (and normal I/O): the only two values this throttle
        sets, and only from or to normal, so a restore puts back exactly what the process had."""
        from . import jobqueue
        return self._live() and jobqueue.set_priority(pid, low)

    def get_mask(self, pid: int):
        return get_affinity(pid)

    def set_mask(self, pid: int, mask: int) -> bool:
        return self._live() and set_affinity(pid, mask)

    def cores(self) -> int:
        return cpu_count()


def get_priority(pid: int):
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = ctypes.c_void_p
            h = k.OpenProcess(0x1000, False, int(pid))               # QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                return int(k.GetPriorityClass(ctypes.c_void_p(h))) or None
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        return os.getpriority(os.PRIO_PROCESS, int(pid))
    except (OSError, AttributeError, ValueError):
        return None

def claude_sessions(config_dir: str | None = None) -> dict:
    """{pid: started epoch seconds or None} from Claude Code's session records (<config>/sessions/<pid>.json)."""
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
            pid = int(d.get("pid") or n[:-5])
            st = d.get("startedAt")
            out[pid] = (float(st) / 1000.0 if float(st) > 1e11 else float(st)) if st else None
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return out


def get_affinity(pid: int):
    """(process mask, system mask) or None when it cannot be read (Windows: GetProcessAffinityMask; elsewhere
    sched_getaffinity, where the system mask is every processor this machine has)."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = ctypes.c_void_p
            h = k.OpenProcess(0x1000, False, int(pid))               # QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
                if not k.GetProcessAffinityMask(ctypes.c_void_p(h), ctypes.byref(pm), ctypes.byref(sm)):
                    return None
                return int(pm.value), int(sm.value)
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        if hasattr(os, "sched_getaffinity"):
            cpus = os.sched_getaffinity(int(pid))
            return sum(1 << c for c in cpus), (1 << cpu_count()) - 1
    except (OSError, AttributeError, ValueError):
        return None
    return None


def set_affinity(pid: int, mask: int) -> bool:
    """Set one process's processor affinity; False when the system refused (gone, not ours) or it cannot here."""
    if not mask:
        return False
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = ctypes.c_void_p
            h = k.OpenProcess(0x0200 | 0x1000, False, int(pid))      # SET_INFORMATION | QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                return bool(k.SetProcessAffinityMask(ctypes.c_void_p(h), ctypes.c_size_t(int(mask))))
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        if hasattr(os, "sched_setaffinity"):
            os.sched_setaffinity(int(pid), [i for i in range(int(mask).bit_length()) if (mask >> i) & 1])
            return True
    except (OSError, AttributeError, ValueError):
        return False
    return False


# ---- the record -------------------------------------------------------------------------------------------
def record_path() -> str:
    return os.path.join(C.gnomonkit_home(), "ram", RECORD)


def load() -> dict:
    try:
        with open(record_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and d.get("v") == STATE_V and isinstance(d.get("held"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"v": STATE_V, "held": {}}


def save(rec: dict) -> None:
    C.ensure_dir(os.path.dirname(record_path()))
    C.atomic_write(record_path(), json.dumps(rec, indent=1))


def _same(entry: dict, p: dict | None) -> str:
    """"same", "gone" (no such pid, or another process holds it now) or "unknown" (no start time to compare)."""
    if p is None:
        return "gone"
    c = p.get("created")
    if not c or not entry.get("created"):
        return "unknown"
    from . import jobqueue
    a, b = jobqueue._epoch(c), jobqueue._epoch(entry["created"])
    return "same" if abs(a - b) <= jobqueue.CREATED_SLACK_S else "gone"


# ---- the pass -----------------------------------------------------------------------------------------------
def roots(plist: list, sessions: dict, names: list) -> set:
    """The session roots in this process list: a recorded session's pid whose process started no later than the
    session record says (a later start is another program that got the pid), and any process with a name in
    `names`."""
    from . import jobqueue
    out = set()
    for p in plist:
        pid = p.get("pid")
        if pid in sessions:
            started, born = sessions[pid], jobqueue._epoch(p.get("created"))
            if started and born and born <= started + ROOT_START_SLACK_S:
                out.add(pid)
        if names and (_names([p.get("name") or ""]) or [""])[0] in names:
            out.add(pid)
    out.discard(None)
    return out


def _born(p: dict) -> float:
    from . import jobqueue
    return jobqueue._epoch((p or {}).get("created"))


def _orphan_of(p: dict, bypid: dict) -> bool:
    """True when the process's recorded parent no longer runs: its pid is gone, or another, younger process
    holds it now."""
    parent = bypid.get(p.get("ppid"))
    return parent is None or (_born(parent) and _born(p) and _born(parent) > _born(p) + 1)


def tree(plist: list, root_pids: set, members: dict | None = None, stop: set | None = None,
         skip: set | None = None) -> list:
    """Every root and everything below it, each pid once (a child is never older than its parent). `members`
    ({pid: created}) are the processes a pass has seen in a session tree before: while a session root runs, one
    still running stays in, and so does a process whose parent was such a member and has exited since (a
    language server whose launcher shim ended, a helper started detached), with everything below it. Only a
    parent some pass saw is known: a shim that started and ended between two passes leaves nothing to tie its
    child to a session, and that child is not taken (it cannot be told from a program the user started through
    a short-lived launcher). `stop`: pids never entered and never walked below. `skip`: pids walked through but
    never listed themselves (the foreground app, the games list, a never-listed name above a session)."""
    from . import jobqueue
    stop, skip = stop or set(), skip or set()
    bypid = {p.get("pid"): p for p in plist}
    members = (members or {}) if root_pids else {}   # once no session runs, what it left behind is not held
    start = set(root_pids)
    for p in plist:
        pid = p.get("pid")
        if pid in members and _same({"created": members[pid]}, p) == "same":
            start.add(pid)                            # seen in a tree before, whoever its parent is now
        elif p.get("ppid") in members and _orphan_of(p, bypid) and _born(p) and members[p["ppid"]] \
                and _born(p) + 1 >= jobqueue._epoch(members[p["ppid"]]):
            start.add(pid)                            # its parent was a member and has exited
    kids = {}
    for p in plist:
        kids.setdefault(p.get("ppid"), []).append(p)
    out, seen = [], set()
    for r in sorted(x for x in start if x is not None):
        todo = [r]
        while todo:
            pid = todo.pop(0)
            if pid in seen or pid in stop:
                continue                          # a stop is never entered, nor anything below it
            seen.add(pid)
            if pid not in skip:
                out.append(pid)
            pborn = _born(bypid.get(pid))
            todo.extend(q.get("pid") for q in kids.get(pid, [])
                        if not (_born(q) and pborn and _born(q) < pborn - jobqueue.CREATED_SLACK_S))
    return out


def _stops(plist: list, safe: set, never: list, root_pids: set, fg=None) -> tuple:
    """(skip, stop) for tree(). Never touched: the protected pids (the foreground app, and the games list with
    everything below it, which protected_pids names one by one) and every never-listed name. Below a protected
    pid the walk goes on (a game's own processes are protected one by one). Below the foreground app (`fg`) and
    a never-listed name it stops (a game, launcher or stream host started from a session keeps everything it
    starts untouched), unless a session root runs below it: the terminal or editor that hosts a session may
    have the focus, and a session opened from the desktop shell, or started by a service or a scheduled task,
    runs below such a name."""
    from . import jobqueue
    roots_ = set(root_pids)
    skip, stop = set(safe), set()
    for p in plist:
        pid = p.get("pid")
        if pid is None or not (pid == fg or (never and (_names([p.get("name") or ""]) or [""])[0] in never)):
            continue
        skip.add(pid)
        below = jobqueue.descendants(pid, plist)
        if roots_.isdisjoint(below):
            stop.add(pid)
            stop.update(below)
    skip.discard(None)
    return skip, stop


def _restore(pid: int, e: dict, ops, p: dict | None) -> str:
    """Put back one held process: "done" (put back, or it changed its own values since and is left as it is),
    "gone" (exited, or its pid went to another program), "keep" (unreadable or refused now: tried again)."""
    who = _same(e, p)
    if who != "same":
        return "gone" if who == "gone" else "keep"
    if e.get("set"):
        m = ops.get_mask(pid)
        if m is None:
            return "keep"                        # unreadable now: tried again next pass
        if m[0] == e["set"] and not ops.set_mask(pid, e["mask"]):
            return "keep"
        e["set"] = None                          # put back, or the process set its own since: left as it is
    if e.get("low"):
        cur = ops.priority(pid)
        if cur is None:
            return "keep"
        if cur == ops.LOWERED and e.get("prio", ops.NORMAL) == ops.NORMAL and not ops.set_low(pid, False):
            return "keep"                        # back to the normal it had failed; any other value is its own
        e["low"] = False
    return "done"


def _throttle_one(pid: int, p: dict, e: dict, held: dict, bypid: dict, since: float, keep: int, ops, out: dict):
    """Lower and narrow one session-tree process not yet held, filling `e` as each change lands. The cores are
    narrowed whatever its priority: a process that runs above or below normal by its own choice keeps that
    priority but still keeps off the game's cores."""
    parent = held.get(p.get("ppid"))
    inherited = (parent is not None and _born(p) >= since - 1
                 and _same(parent, bypid.get(p.get("ppid"))) == "same")
    cur = ops.priority(pid)
    if cur is None:
        out["refused"] += 1                      # access denied (an elevated process, another user's): untouched
        return
    if inherited and parent.get("low") and cur == ops.LOWERED:
        e["low"], e["prio"] = True, parent.get("prio", ops.NORMAL)   # passed on by its lowered parent
    elif cur == ops.NORMAL:
        if ops.set_low(pid, True):
            e["low"], e["prio"] = True, cur
            out["lowered"].append(pid)
        else:
            out["refused"] += 1
    m = ops.get_mask(pid) if keep else None
    if m:
        mcur, msys = m
        orig = parent.get("mask") if inherited and parent.get("set") == mcur and parent.get("mask") else mcur
        want = allowed_mask(orig & msys, keep)
        if want and want == mcur and inherited:
            e["mask"], e["set"] = orig, mcur     # it was born with the narrowed affinity
        elif want and want != mcur:
            if ops.set_mask(pid, want):
                e["mask"], e["set"] = orig, want
                out["narrowed"].append(pid)
            else:
                out["refused"] += 1


def _failed(out: dict, x: Exception) -> None:
    """A call that raised (a fault, not a refusal): counted apart from access denied, its kind kept."""
    out["failed"] = out.get("failed", 0) + 1
    out["fault"] = out.get("fault") or x.__class__.__name__   # not "error": the rest of the pass did change


def _put_back(pid: int, held: dict, ops, bypid: dict, out: dict) -> None:
    try:
        r = _restore(pid, held[pid], ops, bypid.get(pid))
    except Exception:  # noqa: BLE001 - one process failing never loses the pass
        r = "keep"
    if r != "keep":
        held.pop(pid)
        if r == "done":
            out["restored"].append(pid)


def apply(game_on: bool, ops: Ops | None = None, procs=None, cfg: dict | None = None, now: float | None = None,
          write: bool = True) -> dict:
    """One pass. game_on: lower and narrow every session-tree process not yet held (and re-lower a held one that
    went back to normal); off (or `game.session_throttle` turned off): put back what is held. Every pass given a
    process list also remembers which processes are in a session tree, so a helper whose parent exits later is
    still found. `procs`: a process list already read this pass, or a function returning one (None reads one).
    Returns {"held": n, "lowered": [pids], "narrowed": [pids], "restored": [pids], "owed": n, "refused": n,
    "game_cores": n, "cores": n, "error": text}."""
    ops = ops or Ops()
    cfg = cfg or settings()
    now = time.time() if now is None else now
    from . import jobqueue
    with jobqueue.Lock():
        rec = load()
    held = {int(k): v for k, v in rec["held"].items() if isinstance(v, dict)}
    members = {int(k): v for k, v in (rec.get("members") or {}).items()}
    throttle = game_on and cfg["on"]
    n, sys_mask = ops.cores(), 0
    m0 = ops.get_mask(os.getpid()) if throttle else None
    if m0 and m0[1]:
        sys_mask = m0[1]
        n = bin(sys_mask).count("1")              # the processors one affinity mask can name (one group)
    keep = game_cores(cfg["cores_for_game"], n)
    out = {"held": len(held), "lowered": [], "narrowed": [], "restored": [], "owed": 0, "refused": 0,
           "failed": 0, "game_cores": keep, "cores": n, "error": ""}
    if not throttle and not held and procs is None:
        return out                               # nothing to put back and no list to learn the trees from
    try:
        plist = procs() if callable(procs) else procs if procs is not None else ops.processes()
    except Exception as e:  # noqa: BLE001 - no process list: nothing changes
        out["error"] = "the process list could not be read (%s)" % e.__class__.__name__
        return out
    if not plist:
        out["error"] = "the process list was empty"
        return out
    bypid = {p.get("pid"): p for p in plist}
    try:
        fg = ops.foreground() or 0
        safe = set(ops.protected(plist, fg))
        sess = ops.sessions()
    except Exception as e:  # noqa: BLE001 - not knowing what to protect: touch nothing
        out["error"] = "what to protect could not be read (%s)" % e.__class__.__name__
        return out
    root_pids = roots(plist, sess, cfg["session_names"])
    skip, stop = _stops(plist, safe, cfg["never"], root_pids, fg)
    in_tree = tree(plist, root_pids, members, stop, skip)
    kept = False
    if not root_pids and members and not rec.get("kept"):
        kept = True                              # no session found at all: maybe a failed read, so kept one pass
    else:
        members = {pid: bypid[pid].get("created") for pid in in_tree if bypid.get(pid, {}).get("created")}
    new = {"v": STATE_V, "members": {str(k): v for k, v in sorted(members.items())}, "time": now, "kept": kept}
    if throttle:
        since = float(rec.get("since") or now) if rec.get("playing") else now
        for pid in sorted(held):
            if pid in skip or pid in stop:       # it became protected (the foreground app, say): put back now
                _put_back(pid, held, ops, bypid, out)
            elif _same(held[pid], bypid.get(pid)) == "gone":
                held.pop(pid)                    # exited, or its pid went to another program
        for pid in in_tree:
            p = bypid.get(pid) or {}
            if not p.get("created"):
                continue                         # no start time: it could not be told apart later, so not touched
            if pid in held:
                e = held[pid]
                try:
                    if e.get("low") and ops.priority(pid) == ops.NORMAL and ops.set_low(pid, True):
                        out["lowered"].append(pid)   # it raised itself back to normal: lowered again
                    m = ops.get_mask(pid) if e.get("set") else None
                    if m and m[0] == e.get("mask") and m[0] != e["set"] and ops.set_mask(pid, e["set"]):
                        out["narrowed"].append(pid)  # it took back its original cores: narrowed again
                except Exception as x:  # noqa: BLE001 - one process failing never loses the pass
                    _failed(out, x)
                continue
            e = {"created": p.get("created"), "low": False, "prio": None, "mask": None, "set": None}
            try:
                _throttle_one(pid, p, e, held, bypid, since, keep, ops, out)
            except Exception as x:  # noqa: BLE001 - what changed before the error is still recorded below
                _failed(out, x)
            if e["low"] or e["set"]:
                held[pid] = e
        new.update({"playing": True, "since": since, "game_cores": keep, "cores": n, "refused": out["refused"],
                    "failed": out["failed"], "fault": out.get("fault", "")})
    else:
        for pid in sorted(held):
            _put_back(pid, held, ops, bypid, out)
    new["held"] = {str(k): v for k, v in sorted(held.items())}
    out["held"] = len(held) if throttle else 0
    out["owed"] = 0 if throttle else len(held)
    if write:
        with jobqueue.Lock():
            save(new)
    return out


def summary(rec: dict | None = None) -> str:
    """One status line: what the throttle holds now ("" when nothing)."""
    rec = load() if rec is None else rec
    held = rec.get("held") or {}
    refused = int(rec.get("refused") or 0) if rec.get("playing") else 0
    failed = int(rec.get("failed") or 0) if rec.get("playing") else 0
    tail = ("; %d session process%s could not be changed (access denied)" % (refused, "" if refused == 1 else "es")
            if refused else "")
    tail += ("; %d call%s failed (%s)" % (failed, "" if failed == 1 else "s", rec.get("fault") or "an error")
             if failed else "")
    if not held:
        return ("session throttle: nothing lowered" + tail) if tail else ""
    n = len(held)
    narrowed = sum(1 for e in held.values() if isinstance(e, dict) and e.get("set"))
    keep, cores = rec.get("game_cores"), rec.get("cores")
    if not rec.get("playing"):
        return ("session throttle: %d process%s still to put back (priority or cores; tried again each pass)"
                % (n, "" if n == 1 else "es"))
    cores_txt = ("%d of %d cores left to the game, %d process%s kept off them" % (
        keep, cores, narrowed, "" if narrowed == 1 else "es")) if keep else "no cores set aside (priority only)"
    return ("session throttle: %d agent-session process%s at low priority; %s; back to normal when play ends%s"
            % (n, "" if n == 1 else "es", cores_txt, tail))
