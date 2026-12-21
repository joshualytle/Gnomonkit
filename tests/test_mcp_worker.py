"""gnomonkit mcp as one shared worker: the relay starts the shared copy itself, the shared copy restarts its
server and logs why it stopped, a private fallback moves to the shared copy without a restart, and status
counts whole process trees and names what private copies cost.

Synthetic only: a tiny fake stdio MCP server written to a temp folder, GNOMONKIT_HOME in a temp folder, the
shared copy on 127.0.0.1 on a free port. Nothing here reads the real ~/.gnomonkit or starts a real server.
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
GK = CORE / "gnomonkit.py"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import mcp as M  # noqa: E402
from gnomonkit_cmds import ram  # noqa: E402

FAKE = r'''import json, os, sys, threading, time
lock = threading.Lock()
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    name = (m.get("params") or {}).get("name")
    if name == "die":
        sys.stderr.write("synthetic failure: the fake server stops\n")
        sys.stderr.flush()
        os._exit(3)
    if m["method"] == "initialize":
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "fake", "version": "0"}}
    elif m["method"] == "tools/call":
        r = {"content": [{"type": "text", "text": "%s from %d" % (name, os.getpid())}]}
    else:
        r = {"tools": []}
    def reply(mid=m["id"], r=r, wait=name == "slow"):
        if wait:
            time.sleep(2.0)
        with lock:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": r}) + "\n")
            sys.stdout.flush()
    threading.Thread(target=reply).start()
'''

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
INITED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def call(i, name):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": {}}}


def text(answer):
    return answer["result"]["content"][0]["text"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "gk"
    home.mkdir()
    fake = tmp_path / "fake_mcp_server.py"
    fake.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_MCP_AUTOSTART", "off")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    # The fake server answers with its own pid and the tests compare it with the pid the worker recorded for the
    # process it started. In a Windows virtual environment `sys.executable` is a launcher that starts the real
    # interpreter as a child, so the two pids differ and these
    # tests would fail when run from a .venv (never on Linux or outside a venv). The base interpreter is the process itself.
    interpreter = getattr(sys, "_base_executable", None) or sys.executable
    (home / "mcp.toml").write_text('[servers.fake]\ncommand = [%s, %s]\n' % (
        json.dumps(interpreter), json.dumps(str(fake))), encoding="utf-8")
    return {"home": home, "fake": fake}


def run_serve(**kw):
    stop, ready = threading.Event(), []
    t = threading.Thread(target=M.serve, args=("fake", M.server("fake")),
                         kwargs=dict(kw, ready=ready.append, stop=stop), daemon=True)
    t.start()
    for _ in range(300):
        if ready:
            break
        time.sleep(0.05)
    assert ready, "the shared copy did not start"
    return ready[0], stop, t


def wait_for(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def relay_proc(extra=None):
    e = dict(os.environ)
    e.update(extra or {})
    return subprocess.Popen([sys.executable, str(GK), "mcp", "relay", "fake"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=e)


def send(proc, *msgs):
    for m in msgs:
        proc.stdin.write((json.dumps(m) + "\n").encode("utf-8"))
    proc.stdin.flush()


def read(proc, n=1):
    return [json.loads(proc.stdout.readline()) for _ in range(n)]


def by_id(answers):
    return {a["id"]: a for a in answers}


def log_text():
    try:
        return Path(M.log_path("fake")).read_text(encoding="utf-8")
    except OSError:
        return ""


def kill_pid(pid):
    try:
        os.kill(int(pid), signal.SIGTERM)
    except (OSError, ValueError, TypeError):
        pass


# ---- 2. the shared copy stays up and says why it stopped --------------------------------------------------
def test_the_shared_copy_restarts_a_server_that_exits_and_logs_why(env):
    rec, stop, t = run_serve(pauses=(0.1,))
    try:
        first = rec["child"]
        a = relay_proc()
        try:
            send(a, INIT, INITED)
            read(a)
            send(a, call(2, "die"))
            died, = read(a)
            assert "error" in died                                   # the call that killed it fails, plainly
            assert wait_for(lambda: (M.read_record("fake") or {}).get("child") not in (None, first))
            send(a, call(3, "z"))                                    # the same session, no restart of its own
            again, = read(a)
            assert text(again).startswith("z from %d" % M.read_record("fake")["child"])
        finally:
            a.stdin.close()
            a.wait(10)
        log = log_text()
        assert "exit code 3" in log and "synthetic failure: the fake server stops" in log
        assert "up again" in log
        assert any("exit code 3" in e for e in M.events("fake", 5))
    finally:
        stop.set()
        t.join(10)


class _Child:
    pid = 4242


class _FakeShared:
    """Stands in for Shared: alive until told to die, with a reason."""
    made = []
    fail_after = None

    def __init__(self, name, spec):
        if _FakeShared.fail_after is not None and len(_FakeShared.made) >= _FakeShared.fail_after:
            raise C.CommandError("synthetic start failure", 1)
        self.alive, self.child, self.started = True, _Child(), time.monotonic()
        _FakeShared.made.append(self)

    def exit_reason(self, answer=None):
        return "exit code 9"

    def close(self):
        self.alive = False


def test_serve_gives_up_after_failed_starts_in_a_row_and_exits_1(env):
    _FakeShared.made, _FakeShared.fail_after = [], 1                 # starts once, then never again
    stop, got = threading.Event(), []
    t = threading.Thread(target=lambda: got.append(M.serve("fake", M.server("fake"), stop=stop, make=_FakeShared,
                                                           pauses=(0.01,), max_fails=3)), daemon=True)
    t.start()
    assert wait_for(lambda: len(_FakeShared.made) == 1)
    _FakeShared.made[0].alive = False
    t.join(10)
    assert got == [1]
    log = log_text()
    assert "exit code 9" in log and log.count("synthetic start failure") == 2 and "giving up" in log
    assert M.read_record("fake") is None


def test_the_first_start_failing_is_logged_and_raised(env):
    _FakeShared.made, _FakeShared.fail_after = [], 0
    with pytest.raises(C.CommandError):
        M.serve("fake", M.server("fake"), make=_FakeShared)
    assert "could not start" in log_text()


def test_serve_says_so_and_exits_0_when_a_shared_copy_already_runs(env, capsys):
    rec, stop, t = run_serve()
    try:
        assert M.cmd_serve(type("A", (), {"name": "fake"})()) == 0
        assert "already running" in capsys.readouterr().out
    finally:
        stop.set()
        t.join(10)


# ---- 1. the relay starts the shared copy itself ------------------------------------------------------------
class _ThreadServe:
    """A spawn() stand-in: runs `mcp serve` in a thread, so the test can stop it."""

    def __init__(self):
        self.calls, self.stops = 0, []

    def __call__(self, cmd):
        assert cmd[-3:] == ["mcp", "serve", "fake"]
        self.calls += 1
        stop = threading.Event()
        self.stops.append(stop)
        threading.Thread(target=M.serve, args=("fake", M.server("fake")), kwargs={"stop": stop}, daemon=True).start()
        return type("P", (), {"pid": 7, "returncode": None, "poll": lambda s: None})()


def test_two_relays_starting_at_once_start_one_shared_copy(env):
    spawn, got = _ThreadServe(), []
    threads = [threading.Thread(target=lambda: got.append(M.start_shared("fake", wait=20, spawn=spawn)))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    try:
        assert spawn.calls == 1
        assert len(got) == 4 and all(rec and not why for rec, why in got)
        assert len({rec["port"] for rec, _ in got}) == 1
        assert not os.path.exists(M.lock_path("fake"))                     # released once it answered
        assert "a relay started the shared copy" in log_text()
    finally:
        for s in spawn.stops:
            s.set()


def test_a_start_that_fails_gives_the_reason(env):
    dead = type("P", (), {"pid": 8, "returncode": 2, "poll": lambda s: 2})()
    rec, why = M.start_shared("fake", wait=5, spawn=lambda cmd: dead)
    assert rec is None and "exited with code 2" in why
    rec, why = M.start_shared("fake", wait=5, spawn=lambda cmd: (_ for _ in ()).throw(OSError("synthetic")))
    assert rec is None and "could not start" in why and "synthetic" in why


def test_a_stale_start_lock_is_taken_over_and_a_fresh_one_waited_for(env):
    os.makedirs(M.record_dir(), exist_ok=True)
    lock = M.lock_path("fake")
    Path(lock).write_text("1", encoding="utf-8")
    rec, why = M.start_shared("fake", wait=0.3, spawn=lambda cmd: pytest.fail("someone else holds the lock"))
    assert rec is None and "another session is starting" in why
    old = time.time() - 3600
    os.utime(lock, (old, old))
    spawn = _ThreadServe()
    try:
        rec, why = M.start_shared("fake", wait=20, spawn=spawn)
        assert rec and spawn.calls == 1
    finally:
        for s in spawn.stops:
            s.set()


def test_the_relay_starts_a_detached_shared_copy_and_a_second_session_uses_it(env):
    on = {"GNOMONKIT_MCP_AUTOSTART": "on", "GNOMONKIT_MCP_START_WAIT": "30"}
    a = relay_proc(on)
    rec = None
    try:
        send(a, INIT, INITED, call(2, "z"))
        first = by_id(read(a, 2))
        rec = M.read_record("fake")
        assert rec and rec["pid"] not in (a.pid, os.getpid())                # its own process, not the relay
        assert text(first[2]) == "z from %d" % rec["child"]
        b = relay_proc(on)
        try:
            send(b, INIT, INITED, call(2, "z"))
            second = by_id(read(b, 2))
            assert text(second[2]) == "z from %d" % rec["child"]            # the same server: one copy
        finally:
            b.stdin.close()
            b.wait(10)
        a.stdin.close()
        a.wait(10)
        assert M.health(M.read_record("fake"))                               # outlives the session that started it
        assert "a relay started the shared copy" in log_text()
    finally:
        if a.poll() is None:
            a.kill()
        if rec:
            kill_pid(rec["pid"])
            kill_pid(rec["child"])


def test_with_autostart_off_the_relay_runs_a_private_copy_and_logs_why(env):
    a = relay_proc()
    try:
        send(a, INIT, INITED, call(2, "z"))
        out = by_id(read(a, 2))
        assert text(out[2]).startswith("z from ")
    finally:
        a.stdin.close()
        a.wait(10)
    assert M.read_record("fake") is None and "running a private copy for now" in log_text()


# ---- 3. a private copy moves to the shared copy without a restart -----------------------------------------
def test_a_private_copy_moves_to_the_shared_copy_once_one_is_up(env):
    a = relay_proc()
    stop = t = None
    try:
        send(a, INIT, INITED, call(2, "z"))
        out = by_id(read(a, 2))
        private_pid = int(text(out[2]).split()[-1])
        rec, stop, t = run_serve()
        send(a, call(3, "slow"))                     # in flight on the private copy as the move happens
        assert wait_for(lambda: "moved its session" in log_text())
        send(a, call(4, "z"))
        got = by_id(read(a, 2))
        assert text(got[3]) == "slow from %d" % private_pid      # the private copy finished what it was asked
        assert text(got[4]) == "z from %d" % rec["child"]        # new calls go to the shared copy
        assert wait_for(lambda: "stopped its private copy" in log_text())
        assert wait_for(lambda: not _running(private_pid))
        send(a, call(5, "z"))
        assert text(read(a)[0]) == "z from %d" % rec["child"]
    finally:
        a.stdin.close()
        a.wait(10)
        if stop:
            stop.set()
            t.join(10)


def _running(pid):
    return any(p.get("pid") == pid for p in ram.processes())


def test_a_relay_on_the_shared_copy_reopens_its_session_when_the_copy_is_replaced(env):
    rec, stop, t = run_serve()
    a = relay_proc()
    stop2 = t2 = None
    try:
        send(a, INIT, INITED, call(2, "z"))
        read(a, 2)
        stop.set()
        t.join(10)
        rec2, stop2, t2 = run_serve()
        assert rec2["port"] != rec["port"]
        send(a, call(3, "z"))
        assert text(read(a)[0]) == "z from %d" % rec2["child"]
        assert "re-opened its session" in log_text()
    finally:
        a.stdin.close()
        a.wait(10)
        stop.set()
        if stop2:
            stop2.set()
            t2.join(10)


def test_after_a_failed_reopen_queued_requests_fail_fast_instead_of_each_starting_a_copy(env):
    starts = []

    def start():
        starts.append(1)
        return None, "synthetic: could not start"

    old = {"url": "http://127.0.0.1:9/mcp", "token": "t"}
    relay = M.Relay("fake", M.server("fake"), out=open(os.devnull, "wb"), rec=old, start=start)
    assert relay.reopen(old) is False
    assert all(relay.reopen(old) is False for _ in range(5))
    assert starts == [1]
    relay.reopen_failed_at -= M.REOPEN_BACKOFF_S                   # the pause is over: it tries again
    assert relay.reopen(old) is False and starts == [1, 1]


def test_of_two_shared_copies_started_at_once_the_one_whose_record_lost_stops(env, monkeypatch):
    _FakeShared.made, _FakeShared.fail_after = [], None
    real = M.read_record
    calls = []

    def rival(name):
        calls.append(name)
        return real(name) if len(calls) == 1 else {"name": name, "pid": -1, "port": 1}

    monkeypatch.setattr(M, "read_record", rival)
    monkeypatch.setattr(M, "RACE_SETTLE_S", 0.0)
    assert M.serve("fake", M.server("fake"), make=_FakeShared) == 0
    assert "started at the same time; this one stops" in log_text()
    assert not _FakeShared.made[0].alive


# ---- 4. status counts whole trees and names private copies ------------------------------------------------
def _procs(env):
    fake = str(env["fake"])
    serve = "pythonw gnomonkit_launch.py mcp serve fake"
    relay = "python gnomonkit_launch.py mcp relay fake"
    mb = 2 ** 20
    return [
        {"pid": 100, "ppid": 1, "created": 1, "cmd": serve, "bytes": 30 * mb},
        {"pid": 101, "ppid": 100, "created": 2, "cmd": "launcher.exe %s" % fake, "bytes": 10 * mb},
        {"pid": 102, "ppid": 101, "created": 3, "cmd": "interp.exe worker", "bytes": 900 * mb},   # holds the memory
        {"pid": 200, "ppid": 50, "created": 4, "cmd": relay, "bytes": 30 * mb},
        {"pid": 201, "ppid": 200, "created": 5, "cmd": "launcher.exe %s" % fake, "bytes": 10 * mb},
        {"pid": 202, "ppid": 201, "created": 6, "cmd": "interp.exe worker", "bytes": 800 * mb},
        {"pid": 300, "ppid": 60, "created": 7, "cmd": relay, "bytes": 30 * mb},                     # on the shared one
        {"pid": 400, "ppid": 70, "created": 8, "cmd": "launcher.exe %s" % fake, "bytes": 10 * mb},  # a config's own
        {"pid": 401, "ppid": 400, "created": 9, "cmd": "interp.exe worker", "bytes": 700 * mb},
    ]


def test_copies_count_the_whole_tree_not_the_launcher(env):
    got = {p["pid"]: p["bytes"] for p in M.copies(M.server("fake"), _procs(env))}
    assert got == {101: 910 * 2 ** 20, 201: 810 * 2 ** 20, 400: 710 * 2 ** 20}


def test_status_says_which_sessions_are_on_private_copies_and_what_they_cost(env, monkeypatch):
    rec, stop, t = run_serve()
    try:
        row, = M.status(procs=_procs(env))
        assert row["shared"] and row["sessions"] == 2 and row["copies"] == 3
        assert (row["private"], row["private_bytes"]) == (1, 810 * 2 ** 20)
        assert (row["direct"], row["direct_bytes"]) == (1, 710 * 2 ** 20)
        assert row["shared_bytes"] == 910 * 2 ** 20
        lines = "\n".join(M.status_lines(row))
        assert "1 session on it" in lines and "1 session on a private copy, 810 MB in all" in lines
        assert "1 copy started by a config that runs the server itself" in lines
        assert "log: " in lines and "the shared copy is up" in lines
    finally:
        stop.set()
        t.join(10)


def test_ram_cleanup_leaves_a_shared_copy_whose_relay_is_gone():
    procs = [{"pid": 10, "ppid": 9999, "created": 5, "name": "pythonw.exe",
              "cmd": '"pythonw.exe" "C:/x/gnomonkit_launch.py" mcp serve fake', "bytes": 1},
             {"pid": 11, "ppid": 9998, "created": 5, "name": "python.exe", "cmd": "python some_mcp_server.py",
              "bytes": 1}]
    assert [p["pid"] for p in ram.orphans(procs)] == [11]


# ---- 5. every server in mcp.toml, not one ------------------------------------------------------------------
def test_status_covers_every_listed_server(env):
    with open(M.config_path(), "a", encoding="utf-8") as fh:
        fh.write('[servers.other]\ncommand = [%s, %s]\n' % (json.dumps(sys.executable), json.dumps(str(env["fake"]))))
    assert [r["name"] for r in M.status(procs=[])] == ["fake", "other"]


# ---- the login task --------------------------------------------------------------------------------------
def test_the_login_task_has_no_time_limit_and_restarts_on_failure(env, monkeypatch):
    xml = M.task_xml("fake")
    for want in ("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", "<RestartOnFailure>",
                 "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
                 "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
                 "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>", "<LogonTrigger>",
                 "<Repetition><Interval>PT5M</Interval>",              # brings back a serve that gave up or died
                 "mcp serve fake</Arguments>"):
        assert want in xml, want
    if os.name != "nt":
        return
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    seen = []

    def run(args, **kw):
        path = args[args.index("/XML") + 1]
        seen.append((args, Path(path).read_text(encoding="utf-16")))
        return type("R", (), {"returncode": 0, "stdout": "SUCCESS", "stderr": ""})()

    assert M.login_task("fake", False, run=run) == 0
    args, body = seen[0]
    assert args[:5] == ["schtasks", "/Create", "/F", "/TN", "Gnomonkit MCP fake"] and "PT0S" in body
    assert not os.path.exists(args[-1])                                     # the XML file does not stay behind
