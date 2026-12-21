"""The board server stays on the installed version (interjector/boardsup.py) and a caller refused by an old one is
told why (interjector/boardclient.py). Synthetic versions, tokens and processes only: fake workers for the loop,
a real throw-away child for the job object, a fake old server for the 401."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(IJ))
sys.path.insert(0, str(IJ / "hooks"))

from interjector import boardclient as BC  # noqa: E402
from interjector import boardserver as BS  # noqa: E402
from interjector import boardsup as SUP  # noqa: E402
from interjector import servers as SV  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    cfg = tmp_path / "claude"
    (cfg / "plugins").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    return tmp_path


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    """No test touches the machine's real records or locks."""
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))


def install(home: Path, version: str) -> Path:
    root = home / "cache" / version
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "interjector", "version": version}),
                                                         encoding="utf-8")
    rec = {"plugins": {"interjector@demo": [{"scope": "user", "version": version, "installPath": str(root)}]}}
    (home / "claude" / "plugins" / "installed_plugins.json").write_text(json.dumps(rec), encoding="utf-8")
    return root


class FakeProc:
    def __init__(self, pid):
        self.pid, self.code = pid, None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15

    def wait(self, timeout=None):
        return self.code


class FakeWorker(SUP.Worker):
    def __init__(self, pid, version, now):
        super().__init__(FakeProc(pid), version)
        self.started = now
        self.stopped = False

    def stop(self, wait=0):
        self.stopped = True
        self.proc.code = -15 if self.proc.code is None else self.proc.code


class Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def drive(versions, steps, crash_at=(), poll=5.0):
    """Run the loop for len(steps) rounds. versions(i) is the installed version at round i."""
    clock, log, workers = Clock(), [], []
    state = {"i": 0}

    def resolve(_this):
        return f"/dispatch-{versions(state['i'])}.py", versions(state["i"])

    def spawn(script, version, port):
        w = FakeWorker(100 + len(workers), version, clock.now())
        workers.append(w)
        return w

    def sleep(s):
        clock.sleep(s)
        i = state["i"]
        if i in crash_at and workers and workers[-1].proc.code is None:
            workers[-1].proc.code = 1
        state["i"] += 1

    SUP.supervise(8765, "/x/dispatch.py", announce=log.append, spawn=spawn, resolve=resolve, sleep=sleep,
                  now=clock.now, poll=poll, stop=lambda: state["i"] >= steps, end_old=lambda a, port=None: 0)
    return workers, log


def test_a_worker_is_started_on_the_installed_version():
    workers, _log = drive(lambda i: "2.0.0", 3)
    assert [w.version for w in workers] == ["2.0.0"]
    assert workers[0].stopped          # and the supervisor ending ends it


def test_an_update_restarts_the_worker_on_the_new_version():
    workers, log = drive(lambda i: "2.0.0" if i < 2 else "2.1.0", 5)
    assert [w.version for w in workers] == ["2.0.0", "2.1.0"]
    assert workers[0].stopped
    assert any("2.1.0" in line and "restarting" in line for line in log)


def test_a_worker_that_exits_is_started_again_with_a_growing_wait():
    workers, log = drive(lambda i: "2.0.0", 40, crash_at=(0, 3, 5, 8))
    assert len(workers) >= 3
    assert any("ended (exit 1)" in line for line in log)


def test_a_crash_loop_is_slowed_not_spun():
    clock = Clock()
    made = []
    state = {"n": 0}

    def spawn(script, version, port):
        w = FakeWorker(len(made), version, clock.now())
        w.proc.code = 1                 # ends the moment it starts
        made.append(w)
        return w

    def sleep(s):
        clock.sleep(s)
        state["n"] += 1

    SUP.supervise(1, "/x", announce=lambda m: None, spawn=spawn, resolve=lambda t: ("/s", "1"), sleep=sleep,
                  now=clock.now, poll=5.0, stop=lambda: state["n"] >= 60, end_old=lambda a, port=None: 0)
    assert 3 <= len(made) <= 12         # 60 rounds of 5 s: capped by the growing wait, not one start per round


def test_an_unsupervised_old_server_holding_the_port_is_ended(home):
    killed = []
    rows = [{"name": "board", "pid": 4242, "version": "1.0.0"}, {"name": "other", "pid": 7},
            {"name": "board", "pid": 99, "port": 9999}]          # a board on another port is left alone
    assert SUP.end_stale(lambda m: None, running=lambda: rows, kill=killed.append, port=8765) == 1
    assert killed == [4242]


def test_a_second_supervisor_on_the_same_port_stops(home, monkeypatch):
    monkeypatch.setattr(SV.GR, "process_table", lambda: [{"pid": 31337, "ppid": 1, "name": "python", "created": 5}])
    SUP.lock_path(8765).parent.mkdir(parents=True)
    SUP.lock_path(8765).write_text(json.dumps({"pid": 31337, "created": 5, "port": 8765}), encoding="utf-8")
    log = []
    assert SUP.supervise(8765, "/x", announce=log.append, spawn=None, resolve=None, stop=lambda: False,
                         sleep=lambda s: None) == 1
    assert any("already keeps the server" in m for m in log)
    assert SUP.take_lock(8766)[0]                   # another port is free
    monkeypatch.setattr(SV.GR, "process_table", lambda: [])    # the holder is gone: the lock is taken over
    assert SUP.take_lock(8765)[0]


def test_a_new_version_that_will_not_start_goes_back_to_the_last_working_one():
    seen = []

    def versions(i):
        return "1.0.0" if i < 8 else "2.0.0"

    clock, workers, state = Clock(), [], {"i": 0}

    def spawn(script, version, port):
        w = FakeWorker(len(workers), version, clock.now())
        if version == "2.0.0":
            w.proc.code = 1                          # the update is broken: it ends at once
        workers.append(w)
        seen.append(version)
        return w

    def sleep(s):
        clock.sleep(s)
        state["i"] += 1

    SUP.supervise(1, "/x", announce=lambda m: None, spawn=spawn,
                  resolve=lambda t: (f"/d-{versions(state['i'])}.py", versions(state["i"])), sleep=sleep,
                  now=clock.now, poll=10.0, stop=lambda: state["i"] >= 30, end_old=lambda a, port=None: 0)
    assert seen[:2] == ["1.0.0", "2.0.0"]
    assert seen[-1] == "1.0.0"                       # not 2.0.0 forever
    assert seen.count("2.0.0") == 1


def test_an_install_folder_that_is_not_whole_yet_changes_nothing(home):
    install(home, "3.0.0")                           # the record names a folder with no dispatch.py yet
    assert SUP.installed_script("/x/dispatch.py") == (None, "3.0.0")
    workers, _ = drive_with(lambda i: (None, "3.0.0"), 4)
    assert len(workers) == 1 and workers[0].version == ""


def test_a_resolve_that_raises_keeps_the_board_up(home):
    def resolve(i):
        if i == 0:
            return ("/d.py", "1.0.0")
        raise ImportError("the old plugin folder was pruned")

    workers, _ = drive_with(resolve, 6)
    assert len(workers) == 1


def test_a_board_on_another_port_does_not_mislabel_a_refusal(home):
    install(home, "2.0.0")
    SV.register("board", "restart it", root=home / "cache" / "2.0.0", port=9999)
    old = OldServer("start-token", version="2.0.0")
    try:
        _c, _b, why = BC.get("/board.json", "wrong", old.port)
    finally:
        old.close()
    assert "older version" not in why


def test_the_supervisor_prints_the_owner_link(home, monkeypatch, capsys):
    """`board --serve` shows the owner the tokenised link itself: its worker has no console."""
    monkeypatch.syspath_prepend(str(IJ / "skills" / "session-dispatch"))
    before = sys.modules.pop("dispatch", None)
    import dispatch
    sys.modules.pop("dispatch", None)
    if before is not None:
        sys.modules["dispatch"] = before
    monkeypatch.setattr(BS, "get_token", lambda: "tok-" + "a" * 20)
    monkeypatch.setattr(SUP, "supervise", lambda port, script, **k: 0)
    monkeypatch.setattr(dispatch.GR, "is_owner", lambda *a, **k: True)
    assert dispatch.main(["board", "--serve", "--port", "8765"]) == 0
    assert f"http://127.0.0.1:8765/?token=tok-{'a' * 20}" in capsys.readouterr().out
    monkeypatch.setattr(dispatch.GR, "is_owner", lambda *a, **k: False)
    dispatch.main(["board", "--serve", "--port", "8765"])
    assert "token=" not in capsys.readouterr().out


def drive_with(resolve, steps):
    clock, workers, state = Clock(), [], {"i": 0}

    def spawn(script, version, port):
        workers.append(FakeWorker(len(workers), version, clock.now()))
        return workers[-1]

    def sleep(s):
        clock.sleep(s)
        state["i"] += 1

    SUP.supervise(1, "/x/dispatch.py", announce=lambda m: None, spawn=spawn, resolve=lambda t: resolve(state["i"]),
                  sleep=sleep, now=clock.now, poll=5.0, stop=lambda: state["i"] >= steps,
                  end_old=lambda a, port=None: 0)
    return workers, state


def test_the_installed_script_is_found_through_the_install_record(home):
    root = install(home, "3.0.0")
    script = root / "skills" / "session-dispatch" / "dispatch.py"
    script.parent.mkdir(parents=True)
    script.write_text("# fake", encoding="utf-8")
    assert SUP.installed_script("/elsewhere/dispatch.py") == (str(script), "3.0.0")
    install(home, "3.1.0")              # an update: the next look names the new folder (its dispatch.py is missing)
    got, _v = SUP.installed_script(str(script))
    assert (got, _v) == (None, "3.1.0")        # the new folder is not whole yet: change nothing


@pytest.mark.skipif(os.name != "nt", reason="a job object is Windows only; posix uses a process group")
def test_ending_the_supervisor_takes_its_child_with_it():
    job = SUP.Job()
    assert job.handle, "the job object could not be made"
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        assert job.assign(child)
        assert child.poll() is None
        job.close()                     # what the OS does when the supervisor process dies
        assert child.wait(timeout=10) is not None
    finally:
        if child.poll() is None:
            child.kill()


@pytest.mark.skipif(os.name == "nt", reason="a process group is posix only")
def test_the_worker_is_started_in_its_own_group():
    w = SUP.spawn_worker("-c", "1", 0, python=sys.executable)    # `python -c board ...` ends at once
    try:
        assert os.getpgid(w.proc.pid) == w.proc.pid
    finally:
        w.stop(1)


# ---- the 401 ------------------------------------------------------------------------------------------------------
class OldServer:
    """A board server of an older version: it read its token at start and keeps answering with that one."""

    def __init__(self, token, version=None):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.headers.get("X-Board-Token") == outer.token:
                    body, code = b'{"ok": true}', 200
                else:
                    body = json.dumps(dict({"ok": False, "error": "a valid token is required"},
                                           **({"server_version": version} if version else {}))).encode()
                    code = 401
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.token = token
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_a_caller_refused_by_an_older_server_is_told_to_restart_it(home):
    install(home, "2.0.0")
    old = OldServer("start-token")                       # the token file is rewritten after it started
    SV.register("board", "restart it", root=home / "cache" / "1.9.0")   # its record: the version it was loaded from
    (home / "cache" / "1.9.0" / ".claude-plugin").mkdir(parents=True)
    (home / "cache" / "1.9.0" / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"version": "1.9.0"}), encoding="utf-8")
    SV.register("board", "restart it", root=home / "cache" / "1.9.0")
    try:
        code, _body, why = BC.get("/board.json", "rewritten-token", old.port)
    finally:
        old.close()
    assert code == 401
    assert "running an older version; restart it" in why
    assert "/board.json" in why and "1.9.0" in why and "2.0.0" in why


def test_a_refusal_that_names_its_version_needs_no_record(home):
    install(home, "2.0.0")
    old = OldServer("start-token", version="1.5.0")
    try:
        _code, _body, why = BC.get("/api/x", "rewritten-token", old.port)
    finally:
        old.close()
    assert "older version; restart it" in why and "1.5.0" in why


def test_a_refusal_from_the_installed_version_blames_the_token(home):
    install(home, "2.0.0")
    cur = OldServer("t", version="2.0.0")
    try:
        _code, _body, why = BC.get("/board.json", "wrong", cur.port)
    finally:
        cur.close()
    assert "older version" not in why and "token" in why


def test_a_good_token_has_no_explanation(home):
    install(home, "2.0.0")
    cur = OldServer("t")
    try:
        code, body, why = BC.get("/board.json", "t", cur.port)
    finally:
        cur.close()
    assert (code, body, why) == (200, {"ok": True}, "")


def test_a_rewritten_token_file_is_honoured_by_the_current_server(home, monkeypatch):
    """The current server checks every request against the token file, so a rewrite needs no restart."""
    install(home, SV.plugin_version())      # this server runs the installed version
    BS._write_token(BS.token_path(), "first-token-aaaaaaaaaaaaaaaaaaaaaaaa")
    srv = BS.make_server(0, lambda *a, **k: (0, ""), collect=lambda: {})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert BC.get("/board.json", "first-token-aaaaaaaaaaaaaaaaaaaaaaaa", port)[0] == 200
        BS._write_token(BS.token_path(), "second-token-bbbbbbbbbbbbbbbbbbbbbbb")
        code, _b, why = BC.get("/board.json", "first-token-aaaaaaaaaaaaaaaaaaaaaaaa", port)
        assert code == 401 and "token" in why
        assert BC.get("/board.json", "second-token-bbbbbbbbbbbbbbbbbbbbbbb", port)[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
