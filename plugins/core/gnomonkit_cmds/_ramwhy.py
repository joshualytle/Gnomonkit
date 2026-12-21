"""The memory watch's explanation of a high commit charge: why the number is high, not just that it is.

Everything here is read-only. `breakdown()` is pure (it takes the readings as arguments); the three readers
(`pool_sizes`, `pool_tags`, `vm_list`) are the only parts that touch the machine, they never change a setting,
end a process or trim, and each one says in plain words when it cannot read (not Windows, not elevated).

The watch's scheduled task (elevated) calls `breakdown()` on every pass that is within `ram.explain_margin_points`
of the commit hold line, and when `ramwatch diagnose` asked it for a fresh one. `ramwatch status`, `dispatch.py
list`, `gnomonkit ram` and the orchestrator's tick read the stored result with `cause_lines()`.
"""
from __future__ import annotations

import json
import os
import re
import struct
import subprocess

from . import ram
from . import ramwatch as W

GB = 1024 ** 3
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GROUPS = 10
TAGS = 10
LEFTOVERS = 20

BROWSERS = ("chrome", "msedge", "msedgewebview2", "firefox", "brave", "opera", "vivaldi", "safari")
MODEL_NAMES = ("ollama", "ollama_llama_server", "llama-server", "llama-cli", "llamafile", "koboldcpp", "lmstudio",
               "lm studio")
VM_NAMES = ("vmmem", "vmmemwsl", "vmmemcmzygote", "vmwp", "vmcompute", "vboxheadless", "vboxsvc", "qemu-system-x86_64")
TEST_NAMES = ("flutter_tester",)
TEST_CMD = re.compile(r"\b(pytest|jest|vitest|mocha|flutter\s+test|dart\s+test|cargo\s+test|go\s+test)\b|"
                      r"[\\/]test(?:s)?[\\/]|_test\.(?:dart|py)\b", re.I)
MCP_CMD = re.compile(r"\bmcp\b", re.I)
KIND_LABEL = {"session": "session", "mcp": "MCP server", "model": "local model", "browser": "browser",
              "test": "test runner", "vm": "virtual machine", "editor": "editor", "other": "other"}


def kind_of(p: dict) -> str:
    """What a process is, by name and command line: session, mcp, model, browser, test, vm, editor or other."""
    name = ram.base_name(p.get("name"))
    cmd = p.get("cmd") or ""
    if name == "claude":
        return "session"
    if name in VM_NAMES or name.startswith("vmmem"):
        return "vm"
    if name in MODEL_NAMES:
        return "model"
    if name in BROWSERS:
        return "browser"
    if name in TEST_NAMES:
        return "test"
    if name in ram.EDITOR_NAMES:
        return "editor"
    if ram.SHARED_SERVE.search(cmd) or (name in ram.HELPER_NAMES and MCP_CMD.search(cmd)):
        return "mcp"
    if name in ram.HELPER_NAMES and TEST_CMD.search(cmd):
        return "test"
    return "other"


def _size(p: dict) -> int:
    return int(p.get("private") or 0) or int(p.get("bytes") or 0)


def group_by_kind(procs: list, now: float, top: int = GROUPS) -> list:
    """Process private memory grouped by program and kind: name, kind, count, private bytes, oldest age in
    seconds. Biggest first. Without private figures (not Windows) the working set stands in."""
    acc = {}
    for p in procs:
        key = (ram.base_name(p.get("name")), kind_of(p))
        g = acc.setdefault(key, {"name": key[0], "kind": key[1], "count": 0, "private": 0, "oldest": 0.0})
        g["count"] += 1
        g["private"] += _size(p)
        created = W._created_epoch(p.get("created"))
        if created:
            g["oldest"] = max(g["oldest"], max(now - created, 0.0))
    return sorted(acc.values(), key=lambda g: -g["private"])[:top]


def kind_totals(procs: list) -> list:
    acc = {}
    for p in procs:
        k = acc.setdefault(kind_of(p), {"kind": kind_of(p), "count": 0, "private": 0})
        k["count"] += 1
        k["private"] += _size(p)
    return sorted(acc.values(), key=lambda k: -k["private"])


def leftovers(procs: list, cfg: dict, now: float, isdir=os.path.isdir) -> list:
    """Helper processes whose parent session has ended, with the proof: a language or MCP server or test runner
    whose parent is gone, or whose command line names a worktree folder that no longer exists. The list the
    existing cleanup (`gnomonkit ram --clean`, the watch's reap) ends; this only lists them."""
    names = set(cfg.get("reap_names") or []) | set(ram.HELPER_NAMES) | set(TEST_NAMES)
    wide = dict(cfg, reap_names=sorted(names), reap_min_age=0)
    out = []
    for c in W.reap_candidates(procs, wide, now, None, isdir):
        p = next((q for q in procs if q["pid"] == c["pid"]), {})
        out.append({"pid": c["pid"], "name": c["name"], "kind": kind_of(p), "bytes": _size(p) or c["bytes"],
                    "age": max(now - W._created_epoch(p.get("created")), 0.0), "proof": c["proof"]})
    return sorted(out, key=lambda c: -c["bytes"])[:LEFTOVERS]


def should_explain(r: dict, cfg: dict) -> bool:
    """True when the commit charge is within `explain_margin` points of the hold line (or under the free-commit
    floor plus the same margin of the limit), or physical memory is over its trim threshold."""
    if not r:
        return False
    margin = float(cfg.get("explain_margin", 5) or 0)
    hold = float(cfg.get("commit_hold_pct") or 0)
    if "commit_pct" in r:
        if hold and r["commit_pct"] >= hold - margin:
            return True
        floor = float(cfg.get("commit_floor") or 0)
        if floor and r["commit_free"] < floor + r["commit_limit"] * margin / 100.0:
            return True
    trim = float(cfg.get("trim_used_pct") or 0)
    return bool(trim and r.get("used_pct", 0) >= trim - margin)


def breakdown(r: dict, procs: list, pool, vms: list, tags, cfg: dict, now: float, isdir=os.path.isdir,
              elevated: bool = False, windows: bool | None = None, tags_note: str = "") -> dict:
    """The explanation record. `r` is ramwatch.reading(); `pool` {"paged","nonpaged"} bytes or None (not
    available); `vms` the VM list ([] when none or unreadable); `tags` the pool's top tags or None."""
    windows = (os.name == "nt") if windows is None else windows
    private = sum(_size(p) for p in procs)
    used = int(r.get("commit_used") or 0)
    unaccounted = max(used - sum(int(p.get("private") or 0) for p in procs), 0) if used else 0
    out = {"time": now, "windows": windows, "elevated": bool(elevated), "reading": r,
           "processes_private": private, "unaccounted": unaccounted,
           "groups": group_by_kind(procs, now), "kinds": kind_totals(procs),
           "pool": None, "pool_note": "", "vms": vms or [],
           "vm_private": sum(_size(p) for p in procs if kind_of(p) == "vm"),
           "tags": None, "tags_note": tags_note, "leftovers": leftovers(procs, cfg, now, isdir)}
    out["leftover_bytes"] = sum(c["bytes"] for c in out["leftovers"])
    if pool:
        out["pool"] = {"paged": int(pool.get("paged") or 0), "nonpaged": int(pool.get("nonpaged") or 0)}
        out["pool"]["total"] = out["pool"]["paged"] + out["pool"]["nonpaged"]
    else:
        out["pool_note"] = ("kernel pool: not available on this platform" if not windows
                            else "kernel pool: could not be read")
    large = float(cfg.get("explain_large_gb", 4) or 0) * GB
    big = bool(large) and (unaccounted >= large or (out["pool"] or {}).get("total", 0) >= large)
    out["large"] = big
    if big and tags:
        out["tags"] = list(tags)[:TAGS]
    elif big and not tags and not out["tags_note"]:
        out["tags_note"] = ("pool tags: not available on this platform" if not windows else
                            "pool tags: need the elevated watch task" if not elevated else "pool tags: not readable")
    out["advice"] = advice(out)
    return out


# What a pool tag's first letters usually mean (the common Windows ones); anything else is "a driver".
TAG_KINDS = (("Fil", "file system filters and handles"), ("Ntf", "the file system cache and handles"),
             ("Cc", "the file system cache"), ("Mm", "the memory manager"), ("Ob", "object handles"),
             ("Io", "device I/O"), ("Irp", "device I/O"), ("Thr", "threads"), ("Pro", "processes"))
MATERIAL = 0.25               # a part is named only when it is at least this share of the remainder


def tag_kind(tag: str) -> str:
    """A short phrase for what a pool tag belongs to."""
    for prefix, kind in TAG_KINDS:
        if tag.lower().startswith(prefix.lower()):
            return kind
    return "a driver"


def _vm_bytes(b: dict) -> int:
    """Memory the virtual machines hold: their host processes' private memory, or what the running machines
    are assigned when that is larger."""
    assigned = sum(int(v.get("assigned") or 0) for v in b.get("vms") or [] if v.get("state") == "Running")
    return max(int(b.get("vm_private") or 0), assigned)


def advice(b: dict) -> str:
    """What usually fixes the biggest cause (one short sentence), chosen from what the remainder is made of:
    virtual machines when they are a material share of it, the kernel pool when that is, else it is said to be
    unexplained rather than blamed on something."""
    if not b.get("large") and not b.get("leftover_bytes"):
        return ""
    rest = int(b.get("unaccounted") or 0)
    vm = _vm_bytes(b)
    pool = int((b.get("pool") or {}).get("total", 0))
    vm_material = vm >= GB and rest and vm >= rest * MATERIAL
    pool_material = pool >= GB and rest and pool >= rest * MATERIAL
    if vm_material and (not pool_material or vm >= pool):
        return ("a virtual machine holds memory: lower its maximum, set a memory limit for WSL or the container "
                "engine, then shut it down")
    if pool_material:
        tags = b.get("tags") or []
        kind = " (the top tag, %s, is %s)" % (tags[0]["tag"], tag_kind(tags[0]["tag"])) if tags else ""
        return ("kernel pool is the larger part%s: restart the process with the most handles, update the driver "
                "the top tag belongs to, or restart Windows" % kind)
    if rest >= GB:
        return ("the remainder is unexplained: virtual machines and kernel pool are each a small part of it, so "
                "it may be shared sections or a driver; a restart of the biggest program returns what a leak took")
    if b.get("leftover_bytes"):
        return "leftover helpers: `gnomonkit ram --clean` ends them"
    return ""


# ---- reading the machine (each replaced in tests; none of them changes anything) -------------------------------
def pool_sizes():
    """{"paged", "nonpaged"} kernel pool bytes from GetPerformanceInfo, or None off Windows or when unreadable."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class PI(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in (
                "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable", "SystemCache",
                "KernelTotal", "KernelPaged", "KernelNonpaged", "PageSize")] + [
                ("HandleCount", wintypes.DWORD), ("ProcessCount", wintypes.DWORD), ("ThreadCount", wintypes.DWORD)]

        pi = PI()
        pi.cb = ctypes.sizeof(PI)
        if not ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb):
            return None
        return {"paged": int(pi.KernelPaged) * int(pi.PageSize), "nonpaged": int(pi.KernelNonpaged) * int(pi.PageSize)}
    except Exception:  # noqa: BLE001 - an unreadable pool is "could not be read", never a failed pass
        return None


def parse_pool_tags(buf: bytes, ptr: int = 8) -> list:
    """The entries of a SystemPoolTagInformation buffer: [{"tag","paged","nonpaged"}] (bytes in use)."""
    if len(buf) < 4:
        return []
    n = struct.unpack_from("<I", buf, 0)[0]
    size, first, paged_at, non_at = (40, 8, 16, 32) if ptr == 8 else (28, 4, 12, 24)
    fmt = "<Q" if ptr == 8 else "<I"
    out = []
    for k in range(n):
        off = first + k * size
        if off + size > len(buf):
            break
        out.append({"tag": buf[off:off + 4].decode("ascii", "replace"),
                    "paged": struct.unpack_from(fmt, buf, off + paged_at)[0],
                    "nonpaged": struct.unpack_from(fmt, buf, off + non_at)[0]})
    return out


def top_tags(entries: list, n: int = TAGS) -> list:
    return sorted(entries, key=lambda t: -(t["paged"] + t["nonpaged"]))[:n]


def pool_tags(n: int = TAGS):
    """(top tags, note): the pool's biggest tags by bytes in use, read with NtQuerySystemInformation. Needs an
    elevated token; the note says why there are none."""
    if os.name != "nt":
        return None, "pool tags: not available on this platform"
    try:
        import ctypes
        nt = ctypes.windll.ntdll
        size = 1 << 20
        for _ in range(8):
            buf = ctypes.create_string_buffer(size)
            ret = ctypes.c_ulong()
            st = nt.NtQuerySystemInformation(22, buf, size, ctypes.byref(ret)) & 0xFFFFFFFF
            if st != 0xC0000004:
                break
            size = max(size * 2, int(ret.value) + 65536)
        if st != 0:
            return None, ("pool tags: need the elevated watch task" if st == 0xC0000022 else
                          "pool tags: not readable (status 0x%08X)" % st)
        return top_tags(parse_pool_tags(buf.raw, ctypes.sizeof(ctypes.c_void_p)), n), ""
    except Exception as e:  # noqa: BLE001
        return None, "pool tags: not readable (%s)" % e.__class__.__name__


def vm_list(timeout: int = 20) -> list:
    """Hyper-V VMs as [{"name","state","assigned"}] through Get-VM (read-only); [] when there is no Hyper-V or no
    right to read it."""
    if os.name != "nt":
        return []
    ps = ("if(Get-Command Get-VM -ErrorAction SilentlyContinue){@(Get-VM -ErrorAction Stop | Select-Object "
          "Name,@{n='State';e={[string]$_.State}},@{n='Assigned';e={[double]$_.MemoryAssigned}}) | ConvertTo-Json "
          "-Compress}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        data = json.loads(r.stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    data = data if isinstance(data, list) else [data]
    return [{"name": str(d.get("Name") or ""), "state": str(d.get("State") or ""),
             "assigned": int(d.get("Assigned") or 0)} for d in data if isinstance(d, dict)]


# ---- reading it back (status, dispatch list, cleanup, the tick) ------------------------------------------------
def _gb(n) -> str:
    return "%.1f GB" % ((n or 0) / GB)


def _age(seconds) -> str:
    s = float(seconds or 0)
    return "%dd" % (s // 86400) if s >= 2 * 86400 else "%dh" % (s // 3600) if s >= 3600 else "%dm" % (s // 60)


def cause_lines(b, full: bool = False) -> list:
    """Two lines for `ramwatch status`: the biggest groups, then (when true) what no process holds with what
    usually fixes it. `full` is the whole breakdown, for `ramwatch diagnose` and the tick."""
    if not isinstance(b, dict):
        return []
    groups = ", ".join("%s (%s) x%d %s, oldest %s" % (g["name"], KIND_LABEL.get(g["kind"], g["kind"]), g["count"],
                                                     _gb(g["private"]), _age(g["oldest"]))
                       for g in (b.get("groups") or [])[: (GROUPS if full else 3)])
    line1 = "cause: " + (groups or "no processes read")
    if b.get("leftover_bytes"):
        line1 += "; %d leftover helper%s %s (cleanup ends them)" % (
            len(b["leftovers"]), "" if len(b["leftovers"]) == 1 else "s", _gb(b["leftover_bytes"]))
    out = [line1]
    un = b.get("unaccounted") or 0
    if un >= GB or b.get("large"):
        pool = b.get("pool")
        part = ("kernel pool %s" % _gb(pool["total"])) if pool else (b.get("pool_note") or "kernel pool unknown")
        if b.get("vm_private"):
            part += ", virtual machines %s" % _gb(b["vm_private"])
        line2 = "%s is not held by any process (%s)" % (_gb(un), part)
        if b.get("advice"):
            line2 += "; usually fixed by: " + b["advice"]
        out.append(line2)
    elif b.get("advice"):
        out.append("usually fixed by: " + b["advice"])
    if not full:
        return out
    r = b.get("reading") or {}
    head = []
    if "commit_pct" in r:
        head.append("commit %s of %s (%.0f%%)" % (_gb(r["commit_used"]), _gb(r["commit_limit"]), r["commit_pct"]))
    head.append("processes' private memory %s" % _gb(b.get("processes_private")))
    out.insert(0, "; ".join(head))
    out.append("by kind: " + ", ".join("%s x%d %s" % (KIND_LABEL.get(k["kind"], k["kind"]), k["count"],
                                                     _gb(k["private"])) for k in b.get("kinds") or [])[:600])
    for v in b.get("vms") or []:
        out.append("VM %s [%s] assigned %s" % (v["name"], v["state"], _gb(v["assigned"])))
    for t in b.get("tags") or []:
        out.append("pool tag %s: paged %s, non-paged %s" % (t["tag"], _gb(t["paged"]), _gb(t["nonpaged"])))
    if b.get("tags_note") and not b.get("tags"):
        out.append(b["tags_note"])
    for c in b.get("leftovers") or []:
        out.append("leftover: %s %d %s, up %s (%s)" % (c["name"], c["pid"], _gb(c["bytes"]), _age(c["age"]), c["proof"]))
    return out
