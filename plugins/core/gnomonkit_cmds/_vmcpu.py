"""CPU used by virtual machines, read from the hypervisor's own counters.

A virtual machine's work does not show in the process list, so a VM kept busy by a job inside it loads the
host while every process figure looks idle. On Windows the Hyper-V Hypervisor counters report it:

  - `\\Hyper-V Hypervisor Logical Processor(_Total)\\% Total Run Time`: the share of all logical processors that
    ran guest or host code (the machine's CPU use as the hypervisor sees it);
  - `\\Hyper-V Hypervisor Virtual Processor(*)\\% Total Run Time`: per virtual processor, named `<VM name>:Hv VP <n>`;
    a VM's share of the host is the sum over its virtual processors divided by the host's logical processors.

One short `typeperf` read per pass, those two counters only (never per-thread counters, nothing that lists a
process's modules: a heavy read stutters a running game). Where the counters do not exist (Linux, macOS, no
Hyper-V role, no rights to read them) the answer is "not measured" with the reason, never zero. Standard library
only; tests pass the counter text.
"""
from __future__ import annotations

import csv
import os
import re
import subprocess

TOTAL = r"\Hyper-V Hypervisor Logical Processor(_Total)\% Total Run Time"
VIRTUAL = r"\Hyper-V Hypervisor Virtual Processor(*)\% Total Run Time"
_VP = re.compile(r"Virtual Processor\((?P<inst>.*)\)\\[^\\]*$", re.I)      # a VM name may hold parentheses
_LP = re.compile(r"Logical Processor\(_Total\)", re.I)
READ_TIMEOUT_S = 10


def not_measured(reason: str) -> dict:
    return {"measured": False, "reason": reason, "total_pct": None, "vms": []}


def parse(text: str, logical: int) -> dict:
    """The reading from `typeperf <counters> -sc 1` output, or a "not measured" one (no matching column, or a
    value that is not a number: typeperf prints a blank or an error text for a counter it cannot read)."""
    rows = [r for r in csv.reader(l for l in str(text or "").splitlines() if l.startswith('"')) if r]
    if len(rows) < 2:
        return not_measured("the Hyper-V counters were not returned (the role is not installed, they cannot be "
                            "read with these rights, or this Windows names its counters in another language)")
    total, vps = None, {}
    vp_columns = vp_read = 0
    for head, val in zip(rows[0][1:], rows[1][1:]):
        is_vp = bool(_VP.search(head))
        vp_columns += is_vp
        try:
            v = float(val)
        except (TypeError, ValueError):
            continue
        vp_read += is_vp
        if _LP.search(head):
            total = v
            continue
        m = _VP.search(head)
        if not m or ":Hv VP" not in m.group("inst"):
            continue            # the host's own virtual processors ("Hv", "Root VP n") are not a guest
        vm = m.group("inst").rsplit(":Hv VP", 1)[0]
        vps.setdefault(vm, []).append(v)
    if total is None and not vps:
        return not_measured("the Hyper-V counters returned no figure")
    if vp_columns and not vp_read:
        return not_measured("the virtual processor counters returned no figure")
    n = max(int(logical or 0), 1)
    vms = sorted(({"name": name, "cpu_pct": round(sum(v) / n, 1), "vps": len(v)} for name, v in vps.items()),
                 key=lambda x: -x["cpu_pct"])
    return {"measured": True, "reason": "", "total_pct": None if total is None else round(total, 1), "vms": vms}


def read(run=None, logical: int | None = None, windows: bool | None = None) -> dict:
    """One reading. `run(args)` returns typeperf's stdout (tests pass one); `windows` replaces the OS check. The
    read has a hard time limit (READ_TIMEOUT_S): a read that hangs is killed and the answer is "not measured"."""
    if run is None:
        if not (os.name == "nt" if windows is None else windows):
            return not_measured("no hypervisor counters on this system (Hyper-V counters are a Windows feature)")
        run = _typeperf
    try:
        text = run(["typeperf", TOTAL, VIRTUAL, "-sc", "1"])
    except TimedOut:
        return not_measured("the counter read took over %ds and was stopped" % READ_TIMEOUT_S)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return not_measured("typeperf could not run (%s)" % e.__class__.__name__)
    return parse(text, logical or os.cpu_count() or 1)


class TimedOut(Exception):
    """A bounded command ran past its time limit and was stopped."""


def oem_codepage() -> str:
    """The console (OEM) code page that command-line tools write in on Windows ("cp850"); "utf-8" elsewhere."""
    if os.name != "nt":
        return "utf-8"
    try:
        import ctypes
        return "cp%d" % ctypes.windll.kernel32.GetOEMCP()
    except Exception:  # noqa: BLE001
        return "utf-8"


def decode(raw: bytes, codepage: str | None = None) -> str:
    """A tool's output as text, in the console code page on Windows; an odd byte never raises."""
    try:
        return (raw or b"").decode(codepage or oem_codepage(), errors="replace")
    except LookupError:
        return (raw or b"").decode("utf-8", errors="replace")


def run_bounded(args: list, timeout: float, popen=None, kill=None) -> tuple:
    """Run a command (a list of words, no shell) with a hard time limit: (exit code, output text). The output
    goes to a temporary file, not a pipe, so a child that keeps a pipe open cannot hold the caller past the
    limit. On timeout the command and everything it started are killed, without waiting on them, and TimedOut
    is raised. `popen` and `kill` replace subprocess.Popen and the tree kill (tests)."""
    import tempfile
    popen = popen or subprocess.Popen
    group = {} if os.name == "nt" else {"start_new_session": True}     # its own group: killed as one
    with tempfile.TemporaryFile() as out:
        proc = popen(args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **group)
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            (kill or _kill_tree)(proc)
            raise TimedOut("%s ran over %ss and was stopped" % (os.path.basename(str(args[0])), timeout)) from None
        out.seek(0)
        return rc, decode(out.read())


KILL_WAIT_S = 5                  # the tree kill itself is bounded too


def _kill_tree(proc) -> None:
    """Stop a command and everything it started. On Windows taskkill walks the tree from the command (which must
    still be alive for that, so it runs first, waited on for at most KILL_WAIT_S); elsewhere the command was
    started in its own process group, which is killed whole. The command itself is killed last either way."""
    try:
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=KILL_WAIT_S,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, AttributeError):
                pass
        proc.kill()
        try:
            proc.wait(timeout=1)             # reap it; never wait longer
        except (OSError, subprocess.SubprocessError):
            pass
    except OSError:
        pass


def _typeperf(args: list) -> str:
    return run_bounded(args, READ_TIMEOUT_S)[1]


def line(vm: dict | None, top: int = 3) -> str:
    """One status line: "VM CPU: example-vm 42% of the host (total 55%)" or "VM CPU: not measured (why)"."""
    if not isinstance(vm, dict):
        return "VM CPU: not read this pass"
    if not vm.get("measured"):
        return "VM CPU: not measured (%s)" % (vm.get("reason") or "no reason given")
    vms = vm.get("vms") or []
    total = vm.get("total_pct")
    tail = "" if total is None else " (host total %.0f%%)" % total
    if not vms:
        return "VM CPU: no virtual machine running%s" % tail
    return "VM CPU: %s of the host%s" % (", ".join("%s %.0f%%" % (v["name"], v["cpu_pct"]) for v in vms[:top]), tail)


def heavy(vm: dict | None, share: float) -> list:
    """The VMs using more than `share` percent of the host (none when it was not measured or the share is 0)."""
    if not isinstance(vm, dict) or not vm.get("measured") or share <= 0:
        return []
    return [v for v in vm.get("vms") or [] if float(v.get("cpu_pct") or 0) > share]
