"""gnomonkit mcp: one shared copy of a stdio MCP server, the relay sessions run, and its fallback.

Synthetic only: a tiny fake stdio MCP server written to a temp folder, GNOMONKIT_HOME in a temp folder,
and the shared copy bound to 127.0.0.1 on a free port. Nothing here reads the real ~/.gnomonkit or a real server.
"""
import http.client
import json
import os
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

from gnomonkit_cmds import mcp as M  # noqa: E402

FAKE = r'''import json, os, sys, threading, time
lock = threading.Lock()
log = os.environ["FAKE_MCP_LOG"]
def note(s):
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(s + "\n")
note("start %d" % os.getpid())
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        note("notify " + m.get("method", ""))
        continue
    if m["method"] == "initialize":
        note("init")
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "fake", "version": "0"}}
    elif m["method"] == "tools/call" and m["params"].get("name") == "who":
        meta = m["params"].get("_meta") or {}
        r = {"content": [{"type": "text", "text": json.dumps({
            "meta": {k: v for k, v in meta.items() if k.startswith("gnomonkit/")},
            "env": {k: os.environ.get(k) for k in ("GNOMONKIT_CWD", "GNOMONKIT_SESSION")}})}]}
    elif m["method"] == "tools/call":
        r = {"content": [{"type": "text", "text": "%s from %d" % (m["params"].get("name"), os.getpid())}]}
    else:
        r = {"tools": []}
    def reply(mid=m["id"], r=r, wait=m.get("params", {}).get("name") == "slow"):
        if wait:
            time.sleep(1.0)
        with lock:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": r}) + "\n")
            sys.stdout.flush()
    threading.Thread(target=reply).start()
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "gk"
    home.mkdir()
    fake = tmp_path / "fake_mcp_server.py"
    fake.write_text(FAKE, encoding="utf-8")
    log = tmp_path / "fake.log"
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("FAKE_MCP_LOG", str(log))
    monkeypatch.setenv("GNOMONKIT_MCP_AUTOSTART", "off")          # these tests start the shared copy themselves
    (home / "mcp.toml").write_text('[servers.fake]\ncommand = [%s, %s]\n' % (
        json.dumps(sys.executable), json.dumps(str(fake))), encoding="utf-8")
    return {"home": home, "log": log, "fake": fake}


@pytest.fixture
def shared(env):
    stop, ready = threading.Event(), []
    t = threading.Thread(target=M.serve, args=("fake", M.server("fake")),
                         kwargs={"ready": ready.append, "stop": stop}, daemon=True)
    t.start()
    for _ in range(200):
        if ready:
            break
        time.sleep(0.05)
    assert ready, "the shared copy did not start"
    yield ready[0]
    stop.set()
    t.join(10)


def _relay(env, cwd=None, session=None):
    e = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")}
    if session is not None:
        e["CLAUDE_CODE_SESSION_ID"] = session
    return subprocess.Popen([sys.executable, str(GK), "mcp", "relay", "fake"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, env=e, cwd=cwd)


def _who(out):
    return json.loads(out["result"]["content"][0]["text"])


def _talk(proc, msgs, expect):
    for m in msgs:
        proc.stdin.write((json.dumps(m) + "\n").encode("utf-8"))
        proc.stdin.flush()
    out = [json.loads(proc.stdout.readline()) for _ in range(expect)]
    return out


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
INITED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def call(i, name):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": {}}}


def test_two_sessions_share_one_child_initialised_once(env, shared):
    a, b = _relay(env), _relay(env)
    try:
        ra = _talk(a, [INIT, INITED, call(2, "x")], 2)
        rb = _talk(b, [INIT, INITED, call(2, "y")], 2)
    finally:
        for p in (a, b):
            p.stdin.close()
            p.wait(10)
    assert ra[0]["id"] == 1 and ra[0]["result"]["serverInfo"]["name"] == "fake"
    texts = {ra[1]["result"]["content"][0]["text"], rb[1]["result"]["content"][0]["text"]}
    assert ra[1]["id"] == 2 and rb[1]["id"] == 2                     # each client sees its own ids
    pids = {t.split(" from ")[1] for t in texts}
    assert len(pids) == 1                                            # one child answered both
    lines = env["log"].read_text(encoding="utf-8").splitlines()
    assert lines.count("init") == 1 and sum(1 for x in lines if x.startswith("start")) == 1


def test_a_slow_call_does_not_hold_up_another(env, shared):
    a = _relay(env)
    try:
        _talk(a, [INIT, INITED], 1)
        t0 = time.time()
        out = _talk(a, [call(5, "slow"), call(6, "fast")], 2)
    finally:
        a.stdin.close()
        a.wait(10)
    assert [m["id"] for m in out] == [6, 5] and time.time() - t0 < 5


def test_requests_need_the_token_and_a_loopback_origin(env, shared):
    def post(headers):
        c = http.client.HTTPConnection("127.0.0.1", shared["port"], timeout=5)
        c.request("POST", "/mcp", body=json.dumps(INIT), headers=dict({"Content-Type": "application/json"}, **headers))
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    good = {"Authorization": "Bearer " + shared["token"]}
    assert post({}) == 401
    assert post({"Authorization": "Bearer wrong"}) == 401
    assert post(dict(good, Origin="https://example.invalid")) == 403
    assert post(dict(good, Origin="http://localhost:3000")) == 200
    assert post(good) == 200
    rec = json.loads((env["home"] / "mcp" / "fake.json").read_text(encoding="utf-8"))
    assert rec["url"].startswith("http://127.0.0.1:")


def test_relay_falls_back_to_its_own_copy_when_no_shared_copy_runs(env):
    a = _relay(env)
    try:
        out = _talk(a, [INIT, INITED, call(2, "z")], 2)
    finally:
        a.stdin.close()
        a.wait(10)
    assert out[0]["result"]["serverInfo"]["name"] == "fake"
    assert out[1]["result"]["content"][0]["text"].startswith("z from ")


def test_the_record_goes_when_the_shared_copy_stops(env):
    stop, ready = threading.Event(), []
    t = threading.Thread(target=M.serve, args=("fake", M.server("fake")),
                         kwargs={"ready": ready.append, "stop": stop}, daemon=True)
    t.start()
    for _ in range(200):
        if ready:
            break
        time.sleep(0.05)
    rec = M.read_record("fake")
    assert rec and rec["pid"] == os.getpid() and M.health(rec)
    stop.set()
    t.join(10)
    assert M.read_record("fake") is None and not M.health(rec)


def test_copies_counts_the_server_but_not_the_relay(env):
    spec = M.server("fake")
    procs = [{"pid": 1, "cmd": "python %s" % env["fake"], "bytes": 10},
             {"pid": 2, "cmd": "python gnomonkit.py mcp relay fake", "bytes": 5},
             {"pid": 3, "cmd": "python other.py", "bytes": 7}]
    assert [p["pid"] for p in M.copies(spec, procs)] == [1]


def test_a_copy_that_runs_its_own_interpreter_counts_once(env):
    spec = M.server("fake")
    cmd = "python %s" % env["fake"]
    procs = [{"pid": 10, "ppid": 1, "created": 1, "cmd": cmd, "bytes": 1},          # launcher
             {"pid": 11, "ppid": 10, "created": 2, "cmd": "py.exe " + cmd, "bytes": 2},   # its interpreter
             {"pid": 12, "ppid": 11, "created": 3, "cmd": "py3.exe " + cmd, "bytes": 4},  # a worker
             {"pid": 20, "ppid": 2, "created": 4, "cmd": cmd, "bytes": 8}]           # a second, separate copy
    got = M.copies(spec, procs)
    assert [(p["pid"], p["bytes"]) for p in got] == [(10, 7), (20, 8)]


def test_a_reused_pid_does_not_merge_two_copies(env):
    spec = M.server("fake")
    cmd = "python %s" % env["fake"]
    procs = [{"pid": 30, "ppid": 1, "created": 9, "cmd": cmd, "bytes": 1},          # newer, owns the old pid
             {"pid": 31, "ppid": 30, "created": 5, "cmd": cmd, "bytes": 2}]         # its real parent exited
    assert sorted(p["pid"] for p in M.copies(spec, procs)) == [30, 31]


def test_login_task_is_refused_off_a_terminal(env):
    r = subprocess.run([sys.executable, str(GK), "mcp", "login-task", "fake"], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, env=dict(os.environ))
    assert r.returncode == 2


def test_login_task_refuses_an_elevated_shell(env, monkeypatch):
    from gnomonkit_cmds import _common as C
    monkeypatch.setattr(C, "is_elevated", lambda: True)
    ran = []
    with pytest.raises(C.CommandError) as e:
        M.login_task("fake", False, run=lambda *a, **k: ran.append(a))
    assert "Administrator" in str(e.value) and ran == []


def test_status_names_the_repair_for_an_unreadable_launcher(env, capsys, monkeypatch):
    launch = env["home"] / "bin" / "gnomonkit_launch.py"
    assert M.launcher_repair() is None                                 # no launcher: nothing to repair
    launch.parent.mkdir()
    launch.write_text("# synthetic launcher\n", encoding="utf-8")
    assert M.launcher_repair() is None                                 # readable: nothing to repair

    def denied(*a, **k):
        raise PermissionError(13, "Access is denied")
    fix = M.launcher_repair(opener=denied)
    assert "takeown" in fix and "icacls" in fix and str(launch.parent) in fix
    monkeypatch.setattr(M, "launcher_repair", lambda: fix)
    monkeypatch.setattr(M, "status", lambda: [])
    assert M.cmd_status(type("A", (), {"json": False})()) == 0
    assert "takeown" in capsys.readouterr().out


def test_task_and_config_use_the_launcher_once_it_is_installed(env):
    assert "gnomonkit_launch.py" not in M.task_command("fake")         # no launcher: this core's own script
    assert M.relay_entry("fake")["args"][0].endswith("gnomonkit.py")
    launch = env["home"] / "bin" / "gnomonkit_launch.py"
    launch.parent.mkdir()
    launch.write_text("# synthetic launcher\n", encoding="utf-8")
    assert str(launch) in M.task_command("fake")                       # survives a plugin update
    assert M.relay_entry("fake")["args"] == [str(launch), "mcp", "relay", "fake"]


def test_config_prints_the_relay_entry(env):
    r = subprocess.run([sys.executable, str(GK), "mcp", "config", "fake", "--json"], capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, env=dict(os.environ))
    assert r.returncode == 0
    entry = json.loads(r.stdout)["mcpServers"]["fake"]
    assert entry["args"][-3:] == ["mcp", "relay", "fake"]
    r = subprocess.run([sys.executable, str(GK), "mcp", "config", "fake"], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, env=dict(os.environ))
    assert "claude mcp add fake --scope user --" in r.stdout and "install-launcher" in r.stdout


def test_an_unknown_server_is_refused(env):
    r = subprocess.run([sys.executable, str(GK), "mcp", "serve", "nope"], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, env=dict(os.environ))
    assert r.returncode == 2 and "no server 'nope'" in (r.stderr + r.stdout)


def test_each_session_gets_its_own_folder_and_session_id_through_the_shared_copy(env, shared, tmp_path):
    da, db = tmp_path / "project-a", tmp_path / "project-b"
    da.mkdir()
    db.mkdir()
    a, b = _relay(env, cwd=str(da), session="sess-aaa"), _relay(env, cwd=str(db), session="sess-bbb")
    try:
        _talk(a, [INIT, INITED], 1)
        _talk(b, [INIT, INITED], 1)
        wa, = _talk(a, [call(2, "who")], 1)
        wb, = _talk(b, [call(2, "who")], 1)
        wa2, = _talk(a, [call(3, "who")], 1)
    finally:
        for p in (a, b):
            p.stdin.close()
            p.wait(10)
    ma, mb = _who(wa)["meta"], _who(wb)["meta"]
    assert os.path.isabs(ma["gnomonkit/cwd"])
    assert os.path.samefile(ma["gnomonkit/cwd"], da) and ma["gnomonkit/session"] == "sess-aaa"
    assert os.path.samefile(mb["gnomonkit/cwd"], db) and mb["gnomonkit/session"] == "sess-bbb"
    assert _who(wa2)["meta"] == ma                                       # the same for the session's life


def test_a_session_without_an_id_sends_only_its_folder(env, shared, tmp_path):
    a = _relay(env, cwd=str(tmp_path))
    try:
        _talk(a, [INIT, INITED], 1)
        w, = _talk(a, [call(2, "who")], 1)
    finally:
        a.stdin.close()
        a.wait(10)
    meta = _who(w)["meta"]
    assert os.path.samefile(meta["gnomonkit/cwd"], tmp_path) and "gnomonkit/session" not in meta


def test_the_fallback_copy_gets_the_same_values_in_its_environment(env, tmp_path):
    a = _relay(env, cwd=str(tmp_path), session="sess-ccc")
    try:
        _talk(a, [INIT, INITED], 1)
        w, = _talk(a, [call(2, "who")], 1)
    finally:
        a.stdin.close()
        a.wait(10)
    got = _who(w)["env"]
    assert os.path.samefile(got["GNOMONKIT_CWD"], tmp_path) and got["GNOMONKIT_SESSION"] == "sess-ccc"


def test_with_caller_adds_meta_to_requests_and_keeps_the_clients_own():
    req = {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
           "params": {"name": "x", "_meta": {"progressToken": 9, "gnomonkit/cwd": "forged"}}}
    out = M.with_caller(req, "/work/a", "s1")
    assert out["params"]["_meta"] == {"progressToken": 9, "gnomonkit/cwd": "/work/a", "gnomonkit/session": "s1"}
    assert req["params"]["_meta"]["gnomonkit/cwd"] == "forged"           # the original is not changed
    bare = M.with_caller({"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, "/work/a", "")
    assert bare["params"] == {"_meta": {"gnomonkit/cwd": "/work/a"}}
    for msg in ({"jsonrpc": "2.0", "method": "notifications/initialized"},          # not a request
                {"jsonrpc": "2.0", "id": 6, "result": {}},                          # an answer
                {"jsonrpc": "2.0", "id": 7, "method": "x", "params": [1, 2]},       # positional params
                [1, 2]):
        assert M.with_caller(msg, "/work/a", "s1") == msg
