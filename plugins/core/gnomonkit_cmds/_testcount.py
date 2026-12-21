"""A test job that ran no tests is not a pass (#901).

`queue run --kind test` used to report a job by its exit code alone, and a test command can exit 0 having run
nothing: the interpreter has no test runner (`No module named pytest`) and a pipe (`| tail`) hides the error's
exit code, or the runner collected 0 items, or a filter deselected every test. So the queue runs a test job
through this relay: it passes the command's output through unchanged (stdout to stdout, stderr to stderr, raw
bytes) and keeps the last TAIL_BYTES of it in a file, and the queue reads that file with verdict() once the job
ends. Check counts, not exit status.

verdict() answers only from what the output says. A runner that could not be started is always named. "No tests
ran" is named only when the output carries a zero-test marker (pytest's `collected 0 items`, `no tests ran`, a
summary of only deselected tests; unittest's `Ran 0 tests`; jest's `No tests found`; go's `no tests to run`;
dart's `No tests ran`) and no run in the job reports a test that ran. Output the rules do not know (a custom test
script) gives no verdict: the exit code stands. Every runner with a zero marker also has a "tests ran" pattern,
and its markers are anchored to a line, so a run with tests next to an empty one, or a script that quotes a
marker, is never called empty. Each pipe keeps its own tail, so stderr never splits a stdout summary.

Run as a script: python _testcount.py OUTFILE -- COMMAND ...   (one COMMAND argument is a shell line, as the
queue runs it; the exit code is the command's, 128+N for a command ended by signal N). Standard library only.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading

TAIL_BYTES = 64 * 1024

# The test runner could not be started at all.
_RUNNER_MISSING = re.compile(
    r"No module named '?(?:pytest|unittest|nose2?|tox|hypothesis\.extra\.pytestplugin)(?:'|(?![\w.]))"
    r"|\bpytest: (?:command )?not found\b"
    r"|'(?:pytest|py\.test)' is not recognized as an internal or external command"
    r"|\bThe term '(?:pytest|py\.test)' is not recognized\b")
# pytest's closing summary: `=== 3 passed, 1 skipped in 0.12s ===`, or with -q `3 passed in 0.12s`.
_PYTEST_WORD = r"\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|rerun)"
_PYTEST_SUMMARY = re.compile(
    r"^=*\s*((?:no tests ran|%s)(?:, %s)*) in [\d.]+ ?s(?:econds)?(?: \([^)]*\))?\s*=*\s*$" % (_PYTEST_WORD, _PYTEST_WORD),
    re.M)
_RAN = re.compile(r"\b([1-9]\d*) (?:passed|failed|errors?|xfailed|xpassed)\b")
_ZERO = [
    (re.compile(r"\bcollected 0 items\b"), "the test runner collected 0 items"),
    (re.compile(r"^=*\s*no tests ran\b", re.M), "the test runner reports that no tests ran"),
    (re.compile(r"^Ran 0 tests?\b", re.M), "unittest ran 0 tests"),
    (re.compile(r"^\s*(?:[\w@/.:-]+:\s+)?No tests found\b", re.M), "the test runner found no tests"),
    (re.compile(r"\bno tests to run\b"), "the test runner had no tests to run"),
    (re.compile(r"\bNo tests (?:ran|were found)\b"), "the test runner reports that no tests ran"),
    (re.compile(r"\[no test files\]"), "the test runner found no test files"),
    (re.compile(r"^\s*No test is available\b", re.M), "the test runner found no tests"),
    (re.compile(r"^test result: \w+\. 0 passed; 0 failed\b", re.M), "the test runner ran no tests (cargo: 0 passed)"),
    (re.compile(r"^\s*0 passing\b", re.M), "the test runner ran no tests (mocha: 0 passing)"),
]
# Any of these means at least one test ran somewhere in the job.
_POSITIVE = [
    re.compile(r"^Ran [1-9]\d* tests?\b", re.M),                       # unittest
    re.compile(r"\brunning [1-9]\d* tests?\b"),                         # cargo
    re.compile(r"^Tests:\s.*\b[1-9]\d* (?:passed|failed)\b", re.M),     # jest
    # go, per package; a package that only says it had nothing to run is not one
    re.compile(r"^(?:ok|FAIL)\s+\S+\s+(?:[\d.]+s|\(cached\))(?![^\n]*\[no test)", re.M),
    re.compile(r"\+[1-9]\d*(?: -\d+)?: (?:All tests passed|Some tests failed)"),   # dart
    re.compile(r"^\s*Tests\s+.*\b[1-9]\d* (?:passed|failed)\b", re.M),           # vitest
    re.compile(r"^\s*(?:Passed|Failed)!.*\bTotal:\s*[1-9]", re.M),                  # dotnet
    re.compile(r"^\s*Total tests: [1-9]", re.M),                                    # dotnet, older
    re.compile(r"^test result: \w+\. (?:[1-9]\d* passed|\d+ passed; [1-9]\d* failed)", re.M),  # cargo
    re.compile(r"^\s*[1-9]\d* (?:passing|failing)\b", re.M),                         # mocha
    re.compile(r"^\s*[1-9]\d* pending\b", re.M),     # mocha, every test pending: left alone, as all-skipped
]
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def verdict(text: str) -> str | None:
    """Why this test output shows no test ran, or None when it shows tests ran or cannot tell. A run that
    reports a test that ran outweighs a runner that could not be started (a fallback: `pytest || unittest`)."""
    text = _ANSI.sub("", (text or "").replace("\r\n", "\n"))
    summaries = [s.group(1) for s in _PYTEST_SUMMARY.finditer(text)]
    if any(_RAN.search(s) for s in summaries) or any(p.search(text) for p in _POSITIVE):
        return None
    m = _RUNNER_MISSING.search(text)
    if m:
        return "the test runner could not be started (%s)" % m.group(0).strip()
    for s in summaries:
        # Only deselected tests, warnings or nothing: none ran. Every test skipped is left alone (a platform skip).
        if not re.search(r"\b[1-9]\d* skipped\b", s):
            return "the test runner ran no tests (%s)" % s
    for pat, why in _ZERO:
        if pat.search(text):
            return why
    return None


def read_tail(path: str) -> str | None:
    """The kept output, decoded; None when the relay left no file (it did not run, or was ended)."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    return data.decode("utf-8", "replace")


class Tail:
    """The last TAIL_BYTES of one pipe. Adding a chunk costs its own length, however many were kept."""

    def __init__(self):
        self.buf = bytearray()

    def add(self, chunk: bytes) -> None:
        self.buf += chunk
        if len(self.buf) > 2 * TAIL_BYTES:
            del self.buf[:-TAIL_BYTES]

    def value(self) -> bytes:
        return bytes(self.buf[-TAIL_BYTES:])


def _pump(src, dst, tail: Tail, lock: threading.Lock) -> None:
    """Pass one pipe through to `dst` and keep its tail. The pipe is always drained, whatever `dst` does (None, a
    closed or broken stream): a pipe nobody reads would block the command once it fills."""
    while True:
        chunk = src.read1(65536) if hasattr(src, "read1") else src.read(65536)
        if not chunk:
            break
        if dst is not None:
            try:
                dst.write(chunk)
                dst.flush()
            except Exception:  # noqa: BLE001 - output that cannot be shown must not stop the command or the count
                dst = None
        with lock:
            tail.add(chunk)


def _has_console() -> bool:
    """Whether this process has a console its children can share (Windows)."""
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleCP())
    except Exception:  # noqa: BLE001 - unknown: start the command with no window, as before
        return False


CTRL_C_EXIT = 0xC000013A      # Windows: the code of a program ended by Ctrl+C, which the queue reads as stopped


def _stop(p) -> int:
    """End the command (Ctrl+C on the relay) and give its exit code. It shares the console, so it got the Ctrl+C
    too: its own exit is waited for first; one ended here gets the code of a stopped program, not 1."""
    try:
        return p.wait(5)
    except Exception:  # noqa: BLE001 - still running: ended here
        pass
    try:
        p.terminate()
        rc = p.wait(10)
        return CTRL_C_EXIT if os.name == "nt" and rc == 1 else rc
    except Exception:  # noqa: BLE001
        try:
            p.kill()
            return p.wait()
        except Exception:  # noqa: BLE001
            return 143


def _end_with(p, stopped: list) -> None:
    """POSIX: a stop sent to the relay (the queue ends a job by its pid) is passed to the command, so it is never
    orphaned. The handler only signals (the relay's own wait then returns as the command ends) and notes the
    signal in `stopped`; waiting inside it could deadlock on the wait it interrupted."""
    try:
        import signal
        if os.name == "nt" or threading.current_thread() is not threading.main_thread():
            return

        def handler(signum, _frame):
            stopped.append(signum)
            try:
                p.terminate()
            except OSError:
                pass
        signal.signal(signal.SIGTERM, handler)
    except Exception:  # noqa: BLE001 - no handler: the relay ends as before
        pass


def relay(outfile: str, cmd: list, own_signals: bool = False) -> int:
    """Run `cmd` (one argument: a shell line), pass its output through, keep its tail in `outfile`."""
    if len(cmd) == 1:
        argv, shell = cmd[0], True
    else:
        argv, shell = [shutil.which(cmd[0]) or cmd[0]] + list(cmd[1:]), False
    # The command shares the relay's console (so Ctrl+C reaches it); only a relay with none starts it with no
    # window, as a console program started from no console would otherwise open one.
    flags = 0
    if os.name == "nt" and not _has_console():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")        # piped output stays live, as it was on the terminal
    tails = (Tail(), Tail())                       # stdout, stderr: one each, so neither splits the other's lines
    lock = threading.Lock()
    try:
        p = subprocess.Popen(argv, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags,
                             env=env)
    except OSError as e:
        msg = "queue: could not start %s (%s)\n" % (cmd[0], e)
        sys.stderr.write(msg)
        tails[1].add(msg.encode("utf-8", "replace"))
        rc = 127
    else:
        out = getattr(sys.stdout, "buffer", sys.stdout)
        err = getattr(sys.stderr, "buffer", sys.stderr)
        threads = [threading.Thread(target=_pump, args=(p.stdout, out, tails[0], lock), daemon=True),
                   threading.Thread(target=_pump, args=(p.stderr, err, tails[1], lock), daemon=True)]
        for t in threads:
            t.start()
        stopped: list = []
        if own_signals:
            _end_with(p, stopped)
        try:
            rc = p.wait()
        except KeyboardInterrupt:
            rc = _stop(p)
        for t in threads:
            t.join(30)
        if stopped:
            rc = 128 + stopped[0]    # the relay was stopped: the code a stopped job has
        elif rc < 0:
            rc = 128 - rc            # ended by a signal: the code a shell gives, which the queue reads as stopped
    try:
        with lock, open(outfile, "wb") as fh:
            fh.write(b"\n".join(t.value() for t in tails if t.buf))
    except OSError:
        pass
    return rc


def exit_status(rc: int, nt: bool = os.name == "nt") -> int:
    """`rc` as sys.exit() must be given it. Windows reports a crash code (an NTSTATUS such as 0xC0000005)
    unsigned, and sys.exit() with a value past the signed range exits 0xFFFFFFFF instead, which the queue reads
    as a stopped job; its signed form exits with the real code."""
    return rc - 2 ** 32 if nt and rc > 0x7FFFFFFF else rc


def main(argv: list) -> int:
    if len(argv) < 3 or argv[1] != "--":
        sys.stderr.write("usage: _testcount.py OUTFILE -- COMMAND ...\n")
        return 2
    return relay(argv[0], argv[2:], own_signals=True)


if __name__ == "__main__":
    sys.exit(exit_status(main(sys.argv[1:])))
