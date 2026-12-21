"""gnomonkit mcp: one shared copy of a stateless stdio MCP server per machine, instead of one per session.

    gnomonkit mcp status [--json]          each server listed in mcp.toml: is the shared copy up, how many
                                           sessions use it, which run a private copy and what that costs,
                                           and the last lines of its log
    gnomonkit mcp status --candidates      every stdio MCP server command running more than once, listed or not:
                                           the servers worth sharing
    gnomonkit mcp serve NAME               run the shared copy of NAME (foreground), restarting the server when
                                           it exits; a relay or the login task runs this
    gnomonkit mcp relay NAME               what a session's MCP config runs instead of the server: relays to the
                                           shared copy, starting it when none is up; runs a private copy only
                                           when that fails, and moves to the shared copy once one is up
    gnomonkit mcp config NAME [--json]     the config entry and `claude mcp add` line that run the relay
    gnomonkit mcp login-task NAME [--remove]   start `serve NAME` at login (Windows)              terminal only

Which servers are shared is the user's list, in $GNOMONKIT_HOME/mcp.toml:

    [servers.NAME]
    command = ["python", "-m", "some_server"]     # the real stdio server
    env = { SOME_VAR = "value" }                  # optional, added to the environment
    cwd = "/folder"                               # optional

Only list a server that keeps no per-session state: one process answers every session. Then point the
session's MCP config at `gnomonkit mcp relay NAME` (a plugin or overlay changes its .mcp.json command).

The shared copy listens on 127.0.0.1 only, on a port it records with a random token in
$GNOMONKIT_HOME/mcp/NAME.json (0600); a request without the token, or from a page (an Origin that is not
loopback), is refused. It speaks MCP's streamable HTTP transport with JSON responses, so a client can also
use it directly (`"type": "http"`, `"url"`, `"headers": {"Authorization": "Bearer <token>"}`), without the
relay's fallback. The child is initialised once; each client's `initialize` gets that answer, request ids
are rewritten per client, and the server's own notifications and requests to the client are not passed on
(a server that needs them is not shareable). Starts, exits (with exit code and last stderr lines), relays
that fall back and relays that move go to $GNOMONKIT_HOME/mcp/NAME.log.

The relay adds the calling session's working folder and session id to every request's params._meta as
"gnomonkit/cwd" and "gnomonkit/session" (the id only when the session has one); its fallback copy gets
them as GNOMONKIT_CWD and GNOMONKIT_SESSION in its environment instead. docs/RAM.md says how a server
reads them. The names are stable.
"""
from __future__ import annotations

import collections
import http.client
import json
import ntpath
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid

from . import _common as C

PROTOCOL = "2025-06-18"
REQUEST_TIMEOUT_S = 600.0
HEALTH_TIMEOUT_S = 1.5
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TASK_PREFIX = "Gnomonkit MCP "
START_WAIT_S = 15.0           # how long a relay waits for the shared copy it starts (GNOMONKIT_MCP_START_WAIT)
STALE_LOCK_EXTRA_S = 60.0     # a start lock older than the wait plus this was left by a starter that died
SWITCH_POLL_S = 5.0           # how often a relay on a private copy looks for a shared one
START_RETRY_S = 300.0         # how often a relay on a private copy tries to start the shared copy itself
RESTART_PAUSES_S = (1, 2, 5, 10, 30, 60)    # the pause before restarting the server, by failures in a row
MAX_START_FAILS = 6           # failed starts in a row (or deaths within STABLE_S) before serve gives up
STABLE_S = 60.0               # a server that ran this long before it exited starts a fresh failure count
RESTART_WAIT_S = 90.0         # how long a request waits for a restarting server
STDERR_KEEP_LINES = 20
REOPEN_BACKOFF_S = 10.0       # after a failed re-open, requests fail at once for this long
RACE_SETTLE_S = 0.5           # serve re-reads its record after this long, to find a copy started at once
MOVE_SINCE = "1.54.0"         # the first core whose relay moves a private copy to the shared one
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_BREAKAWAY_FROM_JOB = 0x00000008, 0x00000200, 0x01000000
SESSION_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GNOMONKIT_CWD", "GNOMONKIT_SESSION")
LOOPBACK_ORIGINS = ("http://127.0.0.1", "http://localhost", "https://127.0.0.1", "https://localhost")
# What the relay tells the server about the session it runs for. Stable names: servers depend on them.
CWD_KEY, SESSION_KEY = "gnomonkit/cwd", "gnomonkit/session"          # in each request's params._meta
CWD_ENV, SESSION_ENV = "GNOMONKIT_CWD", "GNOMONKIT_SESSION"           # in the fallback copy's environment


# ---- configuration and records -----------------------------------------------------------------
def config_path() -> str:
    return os.path.join(C.gnomonkit_home(), "mcp.toml")


def record_dir() -> str:
    return os.path.join(C.gnomonkit_home(), "mcp")


def record_path(name: str) -> str:
    return os.path.join(record_dir(), "%s.json" % name)


def servers() -> dict:
    """{name: {"command": [...], "env": {...}, "cwd": str|None}} from mcp.toml; {} when it is missing."""
    data = C.read_toml(config_path()) or {}
    out = {}
    for name, s in (data.get("servers") or {}).items():
        if not isinstance(s, dict):
            continue
        cmd = s.get("command")
        if isinstance(cmd, str):
            cmd = [cmd]
        if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
            continue
        env = s.get("env") if isinstance(s.get("env"), dict) else {}
        out[str(name)] = {"command": cmd, "env": {str(k): str(v) for k, v in env.items()},
                          "cwd": s.get("cwd") if isinstance(s.get("cwd"), str) and s.get("cwd") else None}
    return out


def server(name: str) -> dict:
    s = servers().get(name)
    if s is None:
        raise C.CommandError("no server '%s' in %s (add a [servers.%s] table with its command)"
                             % (name, config_path(), name), 2)
    return s


def read_record(name: str) -> dict | None:
    try:
        with open(record_path(name), encoding="utf-8") as fh:
            r = json.load(fh)
        return r if isinstance(r, dict) and r.get("port") and r.get("token") else None
    except (OSError, ValueError):
        return None


def _child_env(s: dict) -> dict:
    env = dict(os.environ)
    env.update(s.get("env") or {})
    return env


# ---- the log ------------------------------------------------------------------------------------
LOG_MAX_BYTES = 64 * 1024
LOG_KEEP_LINES = 200


def log_path(name: str) -> str:
    return os.path.join(record_dir(), "%s.log" % name)


def log_event(name: str, text: str) -> None:
    """One line in $GNOMONKIT_HOME/mcp/NAME.log: when, which process, what happened (starts, exits and their
    reasons, relays falling back or moving). Trimmed to its last lines as it grows. Never raises."""
    line = "%s pid %d: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(),
                                " | ".join(x.strip() for x in str(text).splitlines() if x.strip()))
    path = log_path(name)
    try:
        os.makedirs(record_dir(), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
        if os.path.getsize(path) > LOG_MAX_BYTES:
            with open(path, encoding="utf-8", errors="replace") as fh:
                keep = fh.readlines()[-LOG_KEEP_LINES:]
            C.atomic_write(path, "".join(keep))
    except OSError:
        pass


def events(name: str, n: int = 3) -> list:
    """The last n lines of NAME's log, oldest first; [] when there is none."""
    try:
        with open(log_path(name), encoding="utf-8", errors="replace") as fh:
            return [x.rstrip("\n") for x in fh.readlines()[-n:] if x.strip()]
    except OSError:
        return []


# ---- the shared copy ---------------------------------------------------------------------------
class Shared:
    """One child stdio server, initialised once, answering many HTTP clients."""

    def __init__(self, name: str, spec: dict, popen=subprocess.Popen):
        self.name = name
        self.started = time.monotonic()
        self.err = collections.deque(maxlen=STDERR_KEEP_LINES)     # the child's last stderr lines, for the log
        self.child = popen(spec["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env=_child_env(spec), cwd=spec.get("cwd"),
                           creationflags=NO_WINDOW)
        self.lock = threading.Lock()
        self.next_id = 0
        self.waiting: dict = {}             # child id -> [event, response]
        self.by_client: dict = {}           # (session, client id) -> child id, for cancellations
        self.sessions: set = set()
        self.alive = True
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        if self.child.stderr is not None:
            threading.Thread(target=self._drain_err, daemon=True).start()
        init = self.call({"jsonrpc": "2.0", "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "gnomonkit-mcp-shared", "version": C.core_version()}}}, timeout=60)
        if not init or "result" not in init:
            self.close()
            raise C.CommandError("the server did not answer initialize (%s)" % self.exit_reason(init), 1)
        self.init_result = init["result"]
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _drain_err(self) -> None:
        for raw in iter(self.child.stderr.readline, b""):
            text = raw.decode("utf-8", "replace").strip()
            if text:
                self.err.append(text[:300])

    def exit_reason(self, answer=None) -> str:
        """Why the child stopped, in one line: its exit code (or that it still runs) and its last stderr lines."""
        try:
            code = self.child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            code = None
        parts = ["still running, answered %s" % json.dumps(answer)[:200] if code is None else "exit code %s" % code]
        time.sleep(0.05)                                 # let the stderr reader catch the last lines
        if self.err:
            parts.append("its last output: " + " / ".join(list(self.err)[-3:]))
        return "; ".join(parts)

    def _send(self, msg: dict) -> None:
        data = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
        with self.lock:
            self.child.stdin.write(data)
            self.child.stdin.flush()

    def _read(self) -> None:
        for raw in iter(self.child.stdout.readline, b""):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:          # the server asks the client something: not shared
                try:
                    self._send({"jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32601, "message": "not available through a shared server"}})
                except OSError:
                    break
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                with self.lock:
                    slot = self.waiting.pop(msg["id"], None)
                if slot:
                    slot[1] = msg
                    slot[0].set()
        self.alive = False
        with self.lock:
            slots, self.waiting = list(self.waiting.values()), {}
        for slot in slots:
            slot[0].set()

    def call(self, msg: dict, timeout: float = REQUEST_TIMEOUT_S, key=None) -> dict | None:
        """Send a request under a fresh id; the child's answer (still under that id), or None when it died or
        did not answer in time."""
        if not self.alive:
            return None
        slot = [threading.Event(), None]
        with self.lock:
            self.next_id += 1
            cid = self.next_id
            self.waiting[cid] = slot
            if key is not None:
                self.by_client[key] = cid
        try:
            self._send(dict(msg, id=cid))
        except OSError:
            self.alive = False
        slot[0].wait(timeout if self.alive else 0)
        with self.lock:
            self.waiting.pop(cid, None)
            if key is not None:
                self.by_client.pop(key, None)
        return slot[1]

    def handle(self, session: str, msg) -> dict | None:
        """One client message; the answer to send back, or None for a notification."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        method, mid = msg.get("method"), msg.get("id")
        if "id" not in msg:                              # a notification
            if method == "notifications/cancelled":
                params = msg.get("params") or {}
                with self.lock:
                    cid = self.by_client.get((session, params.get("requestId")))
                if cid is not None:
                    self._send({"jsonrpc": "2.0", "method": method, "params": dict(params, requestId=cid)})
            return None
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": mid, "result": self.init_result}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        if not method:
            return None                                  # a client's answer to nothing we asked
        answer = self.call(msg, key=(session, mid))
        if answer is None:
            return {"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32603, "message": "the shared %s server %s" % (
                    self.name, "stopped" if not self.alive else "did not answer in time")}}
        answer = dict(answer)
        answer["id"] = mid
        return answer

    def close(self) -> None:
        self.alive = False
        try:
            self.child.stdin.close()
        except OSError:
            pass
        try:
            self.child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.child.kill()


class Supervisor:
    """The shared copy's server, kept running. A child that exits is started again after a pause that grows
    with each failure in a row (RESTART_PAUSES_S); every exit goes to the log with its exit code and last
    stderr lines. MAX_START_FAILS failed starts in a row end it (serve then exits 1). Requests that arrive
    while the child restarts wait for it (RESTART_WAIT_S). It answers for HTTP the way one Shared does."""

    def __init__(self, name: str, spec: dict, make=Shared, pauses=None, max_fails=None, on_restart=None):
        self.name, self.spec, self.make = name, spec, make
        self.pauses = tuple(pauses or RESTART_PAUSES_S)
        self.max_fails = MAX_START_FAILS if max_fails is None else max_fails
        self.on_restart = on_restart
        self.sessions: set = set()
        self.cond = threading.Condition()
        self.current = make(name, spec)                  # the first start: a failure raises to serve
        self.stopped = False
        self.restarts = 0

    @property
    def alive(self) -> bool:
        return not self.stopped

    @property
    def child(self):
        return self.current.child

    def _up(self, timeout: float):
        with self.cond:
            self.cond.wait_for(lambda: self.stopped or self.current.alive, timeout)
            return self.current if self.current.alive else None

    def handle(self, session: str, msg) -> dict | None:
        shared = self._up(RESTART_WAIT_S)
        if shared is None:
            mid = msg.get("id") if isinstance(msg, dict) else None
            if not isinstance(msg, dict) or "id" not in msg or not msg.get("method"):
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {
                "code": -32603, "message": "the shared %s server is restarting; try again" % self.name}}
        return shared.handle(session, msg)

    def watch(self, stop: threading.Event) -> int:
        """Keep the child up until `stop` is set (0) or starts fail MAX_START_FAILS times in a row (1)."""
        fails = 0
        while not stop.is_set():
            cur = self.current
            if cur.alive:
                stop.wait(0.2)
                continue
            ran = time.monotonic() - cur.started
            log_event(self.name, "the server exited after %.0f s (%s); starting it again" % (ran, cur.exit_reason()))
            cur.close()
            fails = 0 if ran >= STABLE_S else fails + 1  # one that dies soon after its start counts as failed
            while not stop.is_set():
                if fails >= self.max_fails:
                    log_event(self.name, "giving up: %d failed starts in a row" % fails)
                    with self.cond:
                        self.stopped = True
                        self.cond.notify_all()
                    return 1
                if stop.wait(self.pauses[min(fails, len(self.pauses) - 1)]):
                    break
                try:
                    new = self.make(self.name, self.spec)
                except Exception as e:                   # noqa: BLE001 - any failure to start is logged
                    fails += 1
                    log_event(self.name, "start %d failed: %s" % (fails, e))
                    continue
                with self.cond:
                    self.current = new
                    self.restarts += 1
                    self.cond.notify_all()
                log_event(self.name, "the server is up again (pid %s, restart %d)" % (new.child.pid, self.restarts))
                if self.on_restart:
                    self.on_restart(new)
                break
        return 0

    def close(self) -> None:
        with self.cond:
            self.stopped = True
            self.cond.notify_all()
        self.current.close()


# ---- HTTP: streamable HTTP, JSON responses only ------------------------------------------------
def _origin_ok(origin: str | None) -> bool:
    if not origin:
        return True                                      # not a browser
    o = origin.strip().lower().rstrip("/")
    return any(o == p or o.startswith(p + ":") for p in LOOPBACK_ORIGINS)


def make_server(shared, token: str, port: int = 0):
    """A ThreadingHTTPServer on 127.0.0.1 answering for `shared` (a Supervisor, or one Shared). Not started."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        server_version = "gnomonkit-mcp"
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):                       # quiet: the login task has no console
            pass

        def _reply(self, code: int, body=None, headers=None) -> None:
            data = b"" if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _allowed(self) -> bool:
            if not _origin_ok(self.headers.get("Origin")):
                self._reply(403, {"error": "origin not allowed"})
                return False
            auth = self.headers.get("Authorization") or ""
            if not secrets.compare_digest(auth.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
                self._reply(401, {"error": "token required"})
                return False
            return True

        def do_GET(self):
            if not self._allowed():
                return
            if self.path.split("?")[0] == "/health":
                cur = getattr(shared, "current", shared)
                self._reply(200, {"name": shared.name, "alive": shared.alive, "pid": os.getpid(),
                                  "child": shared.child.pid, "sessions": len(shared.sessions),
                                  "restarting": not cur.alive, "restarts": getattr(shared, "restarts", 0)})
            else:
                self._reply(405, {"error": "no server-sent stream: this server has nothing to push"},
                            {"Allow": "POST, DELETE"})

        def do_DELETE(self):
            if not self._allowed():
                return
            shared.sessions.discard(self.headers.get("Mcp-Session-Id") or "")
            self._reply(200)

        def do_POST(self):
            if not self._allowed():
                return
            if self.path.split("?")[0] != "/mcp":
                self._reply(404, {"error": "not found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"null")
            except ValueError:
                self._reply(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                return
            session = self.headers.get("Mcp-Session-Id") or ""
            headers = {}
            msgs = body if isinstance(body, list) else [body]
            if any(isinstance(m, dict) and m.get("method") == "initialize" for m in msgs):
                session = uuid.uuid4().hex
                headers["Mcp-Session-Id"] = session
            if session:
                shared.sessions.add(session)
            answers = [a for a in (shared.handle(session, m) for m in msgs) if a is not None]
            if not answers:
                self._reply(202, None, headers)
            else:
                self._reply(200, answers if isinstance(body, list) else answers[0], headers)

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    return httpd


def serve(name: str, spec: dict, ready=None, stop: threading.Event | None = None, make=Shared,
          pauses=None, max_fails=None) -> int:
    """Run the shared copy until `stop` is set (0) or its server cannot be kept up (1). The child is restarted
    when it exits (Supervisor); the record is written while it runs and updated on each restart. When another
    shared copy of NAME is already up once this one is ready, this one stops (0) and leaves that one."""
    stop = stop or threading.Event()
    try:
        sup = Supervisor(name, spec, make=make, pauses=pauses, max_fails=max_fails)
    except Exception as e:                               # noqa: BLE001 - logged, then raised to the caller
        log_event(name, "the shared copy could not start: %s" % e)
        raise
    other = read_record(name)
    if other and other.get("pid") != os.getpid() and health(other):
        log_event(name, "another shared copy (pid %s) is already up; this one stops" % other.get("pid"))
        sup.close()
        return 0
    token = secrets.token_urlsafe(32)
    httpd = make_server(sup, token)
    port = httpd.server_address[1]
    rec = {"name": name, "port": port, "token": token, "pid": os.getpid(), "child": sup.child.pid,
           "url": "http://127.0.0.1:%d/mcp" % port, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}

    def write(new=None):
        if new is not None:
            rec["child"] = new.child.pid
        C.atomic_write(record_path(name), json.dumps(rec, indent=1))

    sup.on_restart = write
    write()
    time.sleep(RACE_SETTLE_S)                            # two copies started at once: the last record written wins
    cur = read_record(name)
    if cur and cur.get("pid") != os.getpid():
        log_event(name, "another shared copy (pid %s) started at the same time; this one stops" % cur.get("pid"))
        httpd.server_close()
        sup.close()
        return 0
    log_event(name, "the shared copy is up at %s (server pid %s)" % (rec["url"], rec["child"]))
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    if ready:
        ready(rec)
    code = 0
    try:
        code = sup.watch(stop)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
        sup.close()
        cur = read_record(name)
        if cur and cur.get("pid") == os.getpid() and cur.get("port") == port:
            try:
                os.remove(record_path(name))
            except OSError:
                pass
        log_event(name, "the shared copy stopped (%s)" % ("asked to" if stop.is_set() else "its server would not stay up"))
    return 0 if stop.is_set() else code


# ---- starting the shared copy from a relay -------------------------------------------------------
def lock_path(name: str) -> str:
    return os.path.join(record_dir(), "%s.start" % name)


def start_wait() -> float:
    try:
        return max(0.0, float(os.environ.get("GNOMONKIT_MCP_START_WAIT") or START_WAIT_S))
    except ValueError:
        return START_WAIT_S


def autostart() -> bool:
    """Whether a relay starts the shared copy itself: on unless GNOMONKIT_MCP_AUTOSTART is off/0/no/false."""
    return (os.environ.get("GNOMONKIT_MCP_AUTOSTART") or "").strip().lower() not in ("0", "off", "no", "false")


def _take_lock(path: str, stale_s: float) -> bool:
    """Create `path` exclusively: True when this process now holds it. A lock older than stale_s is left by a
    starter that died, and is taken over."""
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) < stale_s:
                    return False
                os.remove(path)
            except OSError:
                return False
        except OSError:
            return False
    return False


def serve_command(name: str) -> list:
    """`mcp serve NAME` through the launcher, with the windowless interpreter on Windows."""
    py = sys.executable
    if os.name == "nt" and py.lower().endswith("python.exe"):
        w = py[:-len("python.exe")] + "pythonw.exe"
        py = w if os.path.isfile(w) else py
    return [py, stable_script(), "mcp", "serve", name]


def spawn_detached(cmd: list, popen=subprocess.Popen):
    """Start `cmd` so it outlives this relay and its session: its own process group, no console, no session
    variables, and on Windows out of the session's job object where the job allows that."""
    env = {k: v for k, v in os.environ.items() if k not in SESSION_VARS}
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
              cwd=C.gnomonkit_home(), close_fds=True)
    if os.name != "nt":
        return popen(cmd, start_new_session=True, **kw)
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        return popen(cmd, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError:                                      # the job does not allow breaking away
        return popen(cmd, creationflags=flags, **kw)


def start_shared(name: str, wait: float | None = None, spawn=spawn_detached) -> tuple:
    """(record, "") once a shared copy of NAME answers: the one already up, or one this call starts. One
    process at a time starts it (a lock file next to the record); the others wait for it. (None, why) when it
    did not come up within `wait` seconds (GNOMONKIT_MCP_START_WAIT, default START_WAIT_S)."""
    rec = read_record(name)
    if health(rec):
        return rec, ""
    wait = start_wait() if wait is None else wait
    try:
        os.makedirs(record_dir(), exist_ok=True)
    except OSError as e:
        return None, "could not create %s: %s" % (record_dir(), e)
    lock = lock_path(name)
    mine = _take_lock(lock, stale_s=wait + STALE_LOCK_EXTRA_S)
    proc, release = None, mine
    try:
        if mine:
            rec = read_record(name)                      # one may have come up while this waited for the lock
            if health(rec):
                return rec, ""
            try:
                proc = spawn(serve_command(name))
            except OSError as e:
                return None, "could not start `mcp serve %s` (%s)" % (name, e)
            log_event(name, "a relay started the shared copy (pid %s)" % getattr(proc, "pid", "?"))
        deadline = time.monotonic() + wait
        while True:
            rec = read_record(name)
            if health(rec):
                return rec, ""
            if proc is not None and proc.poll() is not None:
                last = events(name, 1)
                return None, "the shared copy exited with code %s as it started%s" % (
                    proc.returncode, ("; its log: " + last[-1]) if last else "")
            if time.monotonic() >= deadline:
                release = False                          # still starting: the lock goes stale on its own
                return None, ("the shared copy this relay started" if mine else
                              "the shared copy another session is starting") + " did not answer within %.0f s" % wait
            time.sleep(0.1)
    finally:
        if release:
            try:
                os.remove(lock)
            except OSError:
                pass


# ---- the relay a session runs ------------------------------------------------------------------
def health(rec: dict | None, timeout: float = HEALTH_TIMEOUT_S) -> bool:
    if not rec:
        return False
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(rec["port"]), timeout=timeout)
        conn.request("GET", "/health", headers={"Authorization": "Bearer " + rec["token"]})
        r = conn.getresponse()
        data = json.loads(r.read() or b"{}")
        conn.close()
        return r.status == 200 and bool(data.get("alive"))
    except (OSError, ValueError, http.client.HTTPException):
        return False


def caller() -> tuple:
    """(working folder, session id) of the session running this relay; the id is "" when it has none."""
    sid = (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID") or "").strip()
    return os.path.abspath(os.getcwd()), sid


def with_caller(msg, cwd: str, session: str):
    """A copy of a client request with the caller's folder (and session id, when there is one) in
    params._meta under CWD_KEY / SESSION_KEY, replacing any the client sent. Anything that is not a request
    (a notification, an answer, positional params) comes back unchanged; a batch is done item by item."""
    if isinstance(msg, list):
        return [with_caller(m, cwd, session) for m in msg]
    if not (isinstance(msg, dict) and msg.get("method") and "id" in msg):
        return msg
    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
        return msg
    meta = dict(params.get("_meta") or {})
    meta[CWD_KEY] = cwd
    if session:
        meta[SESSION_KEY] = session
    else:
        meta.pop(SESSION_KEY, None)
    return dict(msg, params=dict(params, _meta=meta))


class Relay:
    """Between a session's MCP client (this process's stdin and stdout) and the server.

    On the shared copy: each request is posted there, one thread per request so slow tool calls do not queue,
    with this session's folder and id in params._meta (see with_caller). A shared copy that stops answering is
    started again (start_shared) and this session re-opened on it; the request is sent once more.

    On a private copy (no shared copy could be had at start): the relay runs the server itself and passes lines
    both ways unchanged. It looks for a shared copy every poll_s seconds and on each request; once one answers
    it opens its own MCP session there with the client's initialize, sends every new request there, lets the
    private copy finish what it was already asked, then stops it. The client sees one unbroken stream. Every
    START_RETRY_S it also tries to start the shared copy itself."""

    def __init__(self, name: str, spec: dict | None, out, rec: dict | None = None, poll_s: float | None = None,
                 start=None, on_exit=None, retry_s: float | None = None):
        self.name, self.spec, self.out, self.rec = name, spec, out, rec
        self.cwd, self.sid = caller()
        self.session = None
        self.wlock = threading.Lock()                # stdout
        self.rlock = threading.RLock()               # where messages go
        self.slock = threading.Lock()                # one re-open at a time
        self.reopen_failed_at = -REOPEN_BACKOFF_S    # monotonic time of the last failed re-open
        self.swlock = threading.Lock()               # one move off the private copy at a time
        self.first = threading.Event()               # shared requests wait until initialize gave a session id
        self.init_msg = None                         # the client's initialize, to open a session elsewhere
        self.init_answered = threading.Event()
        self.private = rec is None
        self.child = None
        self.inflight: set = set()                   # client request ids the private copy has not answered
        self.asked: set = set()                      # the private copy's requests to the client, unanswered
        self.retiring = False
        self.done = threading.Event()
        self.nudge = threading.Event()
        self.settled = threading.Event()             # the private copy has nothing left in flight
        self.poll_s = SWITCH_POLL_S if poll_s is None else poll_s
        self.retry_s = START_RETRY_S if retry_s is None else retry_s
        self.start = start or (lambda: start_shared(name))
        self.on_exit = on_exit or os._exit
        self.moved = threading.Event()               # set once a private session moved to the shared copy

    # -- output ------------------------------------------------------------------------------------
    def _write(self, msg) -> None:
        self._write_raw(json.dumps(msg, separators=(",", ":")).encode("utf-8"))

    def _write_raw(self, raw: bytes) -> None:
        with self.wlock:
            self.out.write(raw.rstrip(b"\r\n") + b"\n")
            self.out.flush()

    # -- the shared copy ---------------------------------------------------------------------------
    def _http(self, rec: dict, session, msg):
        """POST one message to `rec`: (status, the session id it gave, the answers)."""
        headers = {"Authorization": "Bearer " + rec["token"], "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if session:
            headers["Mcp-Session-Id"] = session
        conn = http.client.HTTPConnection("127.0.0.1", int(rec["port"]), timeout=REQUEST_TIMEOUT_S + 30)
        try:
            conn.request("POST", "/mcp", body=json.dumps(msg).encode("utf-8"), headers=headers)
            r = conn.getresponse()
            data = r.read()
            given = r.getheader("Mcp-Session-Id")
            if r.status in (401, 403, 404):
                raise http.client.HTTPException("the shared copy answered %d" % r.status)
            answers = [] if r.status == 202 or not data else _answers(data, r.getheader("Content-Type") or "")
            return r.status, given, answers
        finally:
            conn.close()

    def _open(self, rec: dict):
        """Open this session on the shared copy `rec` with the client's own initialize (its answer is not passed
        on: the client is already initialised). The session id, or None when that failed."""
        init = dict(self.init_msg or {"jsonrpc": "2.0", "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "gnomonkit-mcp-relay", "version": C.core_version()}}})
        init["id"] = "gnomonkit-relay-open"
        try:
            _, session, answers = self._http(rec, None, with_caller(init, self.cwd, self.sid))
            if not session or not any(isinstance(a, dict) and "result" in a for a in answers):
                return None
            self._http(rec, session, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            return session
        except (OSError, ValueError, http.client.HTTPException):
            return None

    def reopen(self, old: dict | None) -> bool:
        """After the shared copy `old` stopped answering: get one up again and open this session on it."""
        with self.slock:
            if self.rec is not old:
                return True                              # another request already did it
            if time.monotonic() - self.reopen_failed_at < REOPEN_BACKOFF_S:
                return False                             # just failed: requests queued behind it fail fast
            rec, why = self.start()
            session = self._open(rec) if rec else None
            if session is None:
                self.reopen_failed_at = time.monotonic()
                log_event(self.name, "relay %d: lost the shared copy and could not reach a new one: %s"
                          % (os.getpid(), why or "it did not accept the session"))
                return False
            self.rec, self.session = rec, session
            log_event(self.name, "relay %d: re-opened its session on the shared copy at %s" % (os.getpid(), rec.get("url")))
            return True

    def post(self, msg, retry: bool = True) -> None:
        sent = with_caller(msg, self.cwd, self.sid)
        mid = msg.get("id") if isinstance(msg, dict) else None
        is_init = isinstance(msg, dict) and msg.get("method") == "initialize"
        if not is_init:
            self.first.wait(30)
        rec = self.rec
        try:
            _, given, answers = self._http(rec, None if is_init else self.session, sent)
            if is_init and given:
                self.session = given
            for answer in answers:
                self._write(answer)
        except (OSError, ValueError, http.client.HTTPException) as e:
            if retry and not is_init and self.reopen(rec):
                return self.post(msg, retry=False)
            if mid is not None:
                self._write({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32603, "message": "the shared server could not be reached (%s)" % e.__class__.__name__}})
        finally:
            if is_init:
                self.init_answered.set()
                self.first.set()

    # -- the private copy --------------------------------------------------------------------------
    def start_private(self) -> None:
        env = _child_env(self.spec)                  # the session's values, in the private copy's environment
        env[CWD_ENV] = self.cwd
        if self.sid:
            env[SESSION_ENV] = self.sid
        else:
            env.pop(SESSION_ENV, None)
        self.child = subprocess.Popen(self.spec["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      env=env, cwd=self.spec.get("cwd"), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._from_child, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()

    def _from_child(self) -> None:
        child = self.child
        for raw in iter(child.stdout.readline, b""):
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = None
            if isinstance(msg, dict) and "id" in msg:
                with self.rlock:
                    if msg.get("method"):
                        self.asked.add(msg["id"])
                    else:
                        self.inflight.discard(msg["id"])
                        if self.init_msg is not None and msg["id"] == self.init_msg.get("id"):
                            self.init_answered.set()
                    if not (self.inflight or self.asked):
                        self.settled.set()
            self._write_raw(raw)
        self.settled.set()
        if self.retiring or self.done.is_set():
            return
        moved = self.switch()                        # the private copy stopped on its own: move if we can
        with self.rlock:                             # what it was asked and never answered fails plainly
            lost = sorted(self.inflight, key=str)
            self.inflight.clear()
            self.asked.clear()
            self.settled.set()
        for mid in lost:
            self._write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": "the server stopped"}})
        if not moved:
            self.on_exit(child.wait())

    def _to_child(self, raw: bytes) -> None:
        try:
            self.child.stdin.write(raw.rstrip(b"\r\n") + b"\n")
            self.child.stdin.flush()
        except (OSError, ValueError):
            pass

    def switch(self) -> bool:
        """Move this session from its private copy to a shared copy that answers now. False when there is none
        yet, the client is not initialised yet, or the shared copy did not accept the session."""
        with self.swlock:
            return self._switch()

    def _switch(self) -> bool:
        if not self.private or not self.init_answered.is_set():
            return False
        rec = read_record(self.name)
        if not health(rec):
            return False
        session = self._open(rec)
        if session is None:
            return False
        with self.rlock:
            self.rec, self.session, self.private, self.retiring = rec, session, False, True
            if not (self.inflight or self.asked):
                self.settled.set()
            else:
                self.settled.clear()
        self.first.set()
        self.moved.set()
        log_event(self.name, "relay %d: moved its session from a private copy to the shared copy at %s"
                  % (os.getpid(), rec.get("url")))
        threading.Thread(target=self._retire, daemon=True).start()
        return True

    def _retire(self) -> None:
        """Stop the private copy once it has answered everything it was asked before the move."""
        self.settled.wait(REQUEST_TIMEOUT_S)
        child = self.child
        try:
            child.stdin.close()
        except OSError:
            pass
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
        log_event(self.name, "relay %d: stopped its private copy (pid %s)" % (os.getpid(), child.pid))

    def _watch(self) -> None:
        last_start = time.monotonic()
        while not self.done.is_set() and self.private:
            self.nudge.wait(self.poll_s)
            self.nudge.clear()
            if self.done.is_set() or not self.private:
                return
            if self.switch():
                return
            if autostart() and self.spec is not None and time.monotonic() - last_start >= self.retry_s:
                last_start = time.monotonic()
                rec, why = self.start()
                if not (rec and self.switch()) and why:
                    log_event(self.name, "relay %d: still on a private copy: %s" % (os.getpid(), why))

    # -- routing -----------------------------------------------------------------------------------
    def route(self, msg, raw: bytes):
        """Send one client message where it belongs; the thread posting it to the shared copy, if any."""
        is_dict = isinstance(msg, dict)
        is_req = is_dict and bool(msg.get("method")) and "id" in msg
        is_answer = is_dict and not msg.get("method") and "id" in msg
        with self.rlock:
            if is_dict and msg.get("method") == "initialize":
                self.init_msg = msg
            to_child = False
            if self.private:
                to_child = True
                if is_req:
                    self.inflight.add(msg["id"])
                    self.settled.clear()
                elif is_answer:
                    self.asked.discard(msg["id"])
            elif self.child is not None and is_answer and msg["id"] in self.asked:
                to_child = True                          # an answer the private copy is still waiting for
                self.asked.discard(msg["id"])
            elif self.child is not None and is_dict and msg.get("method") == "notifications/cancelled" \
                    and (msg.get("params") or {}).get("requestId") in self.inflight:
                to_child = True
            if to_child:
                self.settled.clear()                     # the child is not retired while this write is pending
        if to_child:
            self._to_child(raw)                          # outside rlock: a full pipe must not stall the reader
            with self.rlock:
                if not (self.inflight or self.asked):
                    self.settled.set()
            if is_req:
                self.nudge.set()                         # "after the next tool call": look for a shared copy
            return None
        t = threading.Thread(target=self.post, args=(msg,), daemon=True)
        t.start()
        return t

    def run(self, inp) -> int:
        if self.private:
            self.start_private()
        threads = []
        for raw in iter(inp.readline, b""):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            t = self.route(msg, raw)
            if t is not None:
                threads.append(t)
                threads = [x for x in threads if x.is_alive()]
        self.done.set()
        for t in threads:
            t.join(5)
        if self.child is not None:
            try:
                self.child.stdin.close()
            except OSError:
                pass
            try:
                return self.child.wait(timeout=10) if self.private else 0
            except subprocess.TimeoutExpired:
                self.child.kill()
        return 0


def _answers(data: bytes, ctype: str) -> list:
    """The JSON-RPC messages in a response body: plain JSON (one or a batch), or a server-sent event stream."""
    if "text/event-stream" in ctype:
        out = []
        for line in data.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                try:
                    out.append(json.loads(line[5:].strip()))
                except ValueError:
                    pass
        return out
    body = json.loads(data)
    return body if isinstance(body, list) else [body]


def relay(name: str, spec: dict | None, inp=None, out=None, start=None) -> int:
    """What a session's MCP config runs. Uses the shared copy when it answers; else starts it (autostart) and
    waits up to GNOMONKIT_MCP_START_WAIT seconds; else runs a private copy that moves over later (Relay)."""
    start = start or (lambda: start_shared(name))
    rec = read_record(name)
    if not health(rec):
        rec, why = None, "no shared copy was up and starting one is off (GNOMONKIT_MCP_AUTOSTART)"
        if spec is not None and autostart():
            rec, why = start()
        if rec is None and spec is not None:
            log_event(name, "relay %d: running a private copy for now: %s" % (os.getpid(), why))
            sys.stderr.write("gnomonkit mcp relay: running a private %s copy for now (%s); it moves to the "
                             "shared copy once one is up\n" % (name, why))
    if rec is None and spec is None:
        sys.stderr.write("gnomonkit mcp relay: no shared %s server is running and %s has no [servers.%s] "
                         "command to fall back to\n" % (name, config_path(), name))
        return 1
    return Relay(name, spec, out or sys.stdout.buffer, rec=rec, start=start).run(inp or sys.stdin.buffer)


# ---- status -------------------------------------------------------------------------------------
def _family(procs: list) -> tuple:
    """({pid: process}, parent(p), {pid: [children]}). A parent must have started before its child, so a
    reused pid never makes a newer process the parent."""
    by_pid = {p.get("pid"): p for p in procs}

    def parent(p):
        q = by_pid.get(p.get("ppid"))
        if q is None or q.get("pid") == p.get("pid") or q.get("created", 0) > p.get("created", 0):
            return None
        return q

    kids: dict = {}
    for p in procs:
        q = parent(p)
        if q is not None:
            kids.setdefault(q.get("pid"), []).append(p)
    return by_pid, parent, kids


def _tree_bytes(p: dict, kids: dict) -> int:
    """The memory of `p` and everything it started (a launcher, its interpreter, workers), each counted once."""
    total, todo, seen = p.get("bytes", 0), [p.get("pid")], {p.get("pid")}
    while todo:
        for c in kids.get(todo.pop(), ()):
            if c.get("pid") not in seen:
                seen.add(c.get("pid"))
                total += c.get("bytes", 0)
                todo.append(c.get("pid"))
    return total


def _is_gk(cmd: str, verb: str, name: str | None = None) -> bool:
    """Whether a command line runs `gnomonkit mcp VERB [NAME]`."""
    low = " %s " % " ".join(str(cmd or "").lower().replace('"', " ").split())
    if "gnomonkit" not in low or (" mcp %s " % verb) not in low:
        return False
    return name is None or (" mcp %s %s " % (verb, name.lower())) in low


def copies(spec: dict, procs: list) -> list:
    """The processes running this server's command: every word of the command after the interpreter
    appears in the command line (case-insensitive), and not the relay or the shared copy itself.
    One copy counts once: a matching process started by another matching one (a launcher .exe that runs
    its own interpreter, which runs a worker) is part of the copy it came from. Its bytes are the whole tree
    it started, whatever those processes are called: the launcher alone is a small part of a copy."""
    words = [os.path.basename(w).lower() for w in spec["command"][1:] if w and not w.startswith("-")] \
        or [os.path.basename(spec["command"][0]).lower()]
    found = []
    for p in procs:
        cmd = str(p.get("cmd") or "").lower()
        if _is_gk(cmd, "relay") or _is_gk(cmd, "serve"):
            continue
        if all(w in cmd for w in words):
            found.append(p)
    _, parent, kids = _family(procs)
    matched = {p.get("pid") for p in found}

    def top(p):
        seen = {p.get("pid")}
        while True:
            q = parent(p)
            if q is None or q.get("pid") not in matched or q.get("pid") in seen:
                return p
            seen.add(q.get("pid"))
            p = q

    out, index = [], set()
    for p in found:
        t = top(p)
        if t.get("pid") not in index:
            index.add(t.get("pid"))
            out.append(dict(t, bytes=_tree_bytes(t, kids)))
    return out


def origin(p: dict, procs: list, name: str) -> str:
    """Who started a copy: "shared" (the shared copy's serve process), "private" (a relay's private copy) or
    "direct" (a session config that runs the server itself)."""
    _, parent, _ = _family(procs)
    q, seen = parent(p), set()
    while q is not None and q.get("pid") not in seen:
        seen.add(q.get("pid"))
        if _is_gk(q.get("cmd"), "serve", name):
            return "shared"
        if _is_gk(q.get("cmd"), "relay", name):
            return "private"
        q = parent(q)
    return "direct"


def relays(procs: list, name: str) -> list:
    """The relay processes for NAME, one per session: a relay run through the launcher counts once."""
    _, parent, _ = _family(procs)
    mine = [p for p in procs if _is_gk(p.get("cmd"), "relay", name)]
    pids = {p.get("pid") for p in mine}
    return [p for p in mine if (parent(p) or {}).get("pid") not in pids]


def status(procs=None) -> list:
    """Each server in mcp.toml: {name, shared, url, copies, bytes, shared_bytes, sessions, private,
    private_bytes, direct, direct_bytes, events}. `copies`/`bytes` count every copy running (shared, private
    and direct) with all each started; `sessions` is how many relays run; `events` the log's last lines."""
    if procs is None:
        from . import ram
        procs = ram.processes()
    rows = []
    for name, spec in sorted(servers().items()):
        rec = read_record(name)
        up = health(rec)
        found = copies(spec, procs)
        kinds = {"shared": [], "private": [], "direct": []}
        for p in found:
            kinds[origin(p, procs, name)].append(p)
        rows.append({"name": name, "shared": up, "url": rec.get("url") if up and rec else None,
                     "copies": len(found), "bytes": sum(p.get("bytes", 0) for p in found),
                     "shared_bytes": sum(p.get("bytes", 0) for p in kinds["shared"]),
                     "sessions": len(relays(procs, name)),
                     "private": len(kinds["private"]), "private_bytes": sum(p.get("bytes", 0) for p in kinds["private"]),
                     "direct": len(kinds["direct"]), "direct_bytes": sum(p.get("bytes", 0) for p in kinds["direct"]),
                     "events": events(name, 3)})
    return rows


def _size(n: int) -> str:
    return "%.1f GB" % (n / 2 ** 30) if n >= 2 ** 30 else "%.0f MB" % (n / 2 ** 20)


def status_lines(r: dict) -> list:
    """The plain-words report for one status row."""
    pad = " " * 21
    if r["shared"]:
        on = max(0, r["sessions"] - r["private"])
        head = "shared copy up at %s (%s with what it started); %d session%s on it" % (
            r["url"], _size(r["shared_bytes"]), on, "" if on == 1 else "s")
    else:
        head = "no shared copy running"
    lines = ["%-20s %s" % (r["name"], head)]
    if r["private"]:
        lines.append(pad + "%d session%s on a private copy, %s in all: %s" % (
            r["private"], "" if r["private"] == 1 else "s", _size(r["private_bytes"]),
            "each moves to the shared copy within a minute" if r["shared"] else
            "each moves to the shared copy once one is up (the next session's relay starts it)"))
        lines.append(pad + "a relay from before core %s cannot move: that session moves when it restarts or "
                     "reconnects the server in /mcp" % MOVE_SINCE)
    if r["direct"]:
        lines.append(pad + "%d cop%s started by a config that runs the server itself, not the relay, %s in all: "
                     "point that config at `gnomonkit mcp relay %s` (`--candidates` shows the command lines)" % (
                         r["direct"], "y" if r["direct"] == 1 else "ies", _size(r["direct_bytes"]), r["name"]))
    if not (r["shared"] or r["private"] or r["direct"]):
        lines[0] += "; nothing runs it now"
    for e in r.get("events") or ():
        lines.append(pad + "log: " + e)
    return lines


SERVER_RUNTIMES = ("node", "python", "python3", "pythonw", "uv", "uvx", "npx", "deno", "bun", "dart",
                   "dartaotruntime", "java", "dotnet", "docker")
LAUNCH_SHELLS = ("cmd",)             # `cmd /c npx ...`, how a Windows MCP config often starts a server
LSP_PATTERN = re.compile(r"language[-_]server|analysis[-_]server|--lsp\b|\blsp\b", re.I)
MCP_PATTERN = re.compile(r"mcp", re.I)


def _base(name: str) -> str:
    n = ntpath.basename(str(name or "").strip()).lower()      # ntpath: splits on / and \ on every OS
    return n[:-4] if n.endswith(".exe") else n


def _is_claude(p: dict) -> bool:
    cmd = str(p.get("cmd") or "").lower()
    return _base(p.get("name")) == "claude" or "claude-code" in cmd or "@anthropic-ai" in cmd


def command_key(cmd: str) -> str:
    """A command line with its program's folder dropped ("C:/x/node.exe" a.js -> node a.js) and spaces
    collapsed, so the same server started from different sessions reads the same."""
    s = str(cmd or "").strip()
    if s.startswith('"'):
        prog, _, rest = s[1:].partition('"')
    else:
        prog, _, rest = s.partition(" ")
    return " ".join([_base(prog)] + rest.split()).strip()


def candidates(procs: list, specs: dict) -> list:
    """Each stdio MCP server command running more than once: [{command, copies, bytes, pids, listed}], biggest
    first. A server is a runtime process (node, python, uvx, ...) that a Claude session started (directly or
    through `cmd /c`), or one whose command line says mcp; not a language server, not the relay or shared copy.
    One copy counts once with everything it started (an npx wrapper's child, a worker), bytes included.
    `listed` is the mcp.toml name whose command it runs, else None."""
    by_pid = {p["pid"]: p for p in procs}

    def parent(p):
        q = by_pid.get(p.get("ppid"))
        return q if q is not None and q["pid"] != p["pid"] and q.get("created", 0) <= p.get("created", 0) else None

    def started_by_claude(p):
        q = parent(p)
        if q is not None and _base(q.get("name")) in LAUNCH_SHELLS:
            q = parent(q)
        return q is not None and _is_claude(q)

    def is_server(p):
        cmd = str(p.get("cmd") or "")
        if _base(p.get("name")) not in SERVER_RUNTIMES or LSP_PATTERN.search(cmd):
            return False
        low = cmd.lower()
        if "gnomonkit" in low and (" mcp relay " in low + " " or " mcp serve " in low + " "):
            return False
        return started_by_claude(p) or bool(MCP_PATTERN.search(cmd))

    servers_ = {p["pid"] for p in procs if is_server(p)}
    kids = {}
    for p in procs:
        q = parent(p)
        if q is not None:
            kids.setdefault(q["pid"], []).append(p)

    def tree_bytes(p):
        total, todo, seen = p.get("bytes", 0), [p["pid"]], {p["pid"]}
        while todo:
            for c in kids.get(todo.pop(), ()):
                if c["pid"] not in seen:
                    seen.add(c["pid"])
                    total += c.get("bytes", 0)
                    todo.append(c["pid"])
        return total

    groups = {}
    for pid in sorted(servers_):
        p = by_pid[pid]
        up = parent(p)
        if up is not None and up["pid"] in servers_:
            continue                                     # part of a copy already counted from its top
        key = command_key(p.get("cmd"))
        g = groups.setdefault(key.lower(), {"command": key, "copies": 0, "bytes": 0, "pids": [], "listed": None})
        g["copies"] += 1
        g["bytes"] += tree_bytes(p)
        g["pids"].append(pid)
        if g["listed"] is None:
            g["listed"] = next((n for n, s in sorted(specs.items()) if copies(s, [p])), None)
    return sorted((g for g in groups.values() if g["copies"] > 1), key=lambda g: (-g["bytes"], g["command"]))


# ---- start at login (Windows) ------------------------------------------------------------------
def stable_script() -> str:
    """What a login task or a session's MCP config should run: the launcher that `install-launcher` wrote,
    which finds the core plugin's current folder each time, else this core's own gnomonkit.py. The core
    folder's name holds its version, so a task or config that names it stops working at the next update."""
    from . import launcher
    path = os.path.join(launcher.launcher_dir(), "gnomonkit_launch.py")
    return path if os.path.isfile(path) else C.gnomonkit_script()


def task_python() -> str:
    return sys.executable.replace("python.exe", "pythonw.exe") if sys.executable.lower().endswith("python.exe") \
        else sys.executable


def task_command(name: str) -> str:
    return '"%s" "%s" mcp serve %s' % (task_python(), stable_script(), name)


def task_xml(name: str) -> str:
    """The login task, as Task Scheduler XML: start at this user's logon, no time limit (the default stops a
    task after 72 hours), keep running on battery, start again a minute after a failure, one instance."""
    from xml.sax.saxutils import escape
    user = "%s\\%s" % (os.environ.get("USERDOMAIN") or ".", os.environ.get("USERNAME") or "")
    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>%(desc)s</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition><Enabled>true</Enabled><UserId>%(user)s</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>%(user)s</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>%(py)s</Command><Arguments>%(args)s</Arguments></Exec></Actions>
</Task>
""" % {"desc": escape("Gnomonkit: the shared copy of the %s MCP server" % name), "user": escape(user),
       "py": escape(task_python()), "args": escape('"%s" mcp serve %s' % (stable_script(), name))}


def relay_entry(name: str) -> dict:
    """The MCP config entry (the .mcp.json shape) that runs the relay for NAME."""
    return {"command": C.python_name(), "args": [stable_script(), "mcp", "relay", name]}


def launcher_repair(opener=open) -> str | None:
    """When the launcher exists but this process can't read it (written from an Administrator terminal,
    so owned by Administrators), the commands that repair it; else None."""
    from . import launcher
    folder = launcher.launcher_dir()
    path = os.path.join(folder, "gnomonkit_launch.py")
    if not os.path.isfile(path):
        return None
    try:
        with opener(path, "rb") as fh:
            fh.read(1)
        return None
    except OSError:
        pass
    return ("the launcher %s can't be read, so the relay and login task that run it fail to connect (it was "
            "probably written from an Administrator terminal). To repair it, open an Administrator terminal and "
            "run these two lines; they give the folder back to your account and do nothing else:\n"
            '  takeown /F "%s" /R          (makes you the owner of the folder and its files)\n'
            '  icacls "%s" /grant "%%USERNAME%%:F" /T   (gives your account full access to them)\n'
            "Or delete the folder and run `%s` again from a normal terminal."
            % (path, folder, folder, C.command_line("install-launcher")))


def _task_exists(task: str, run=subprocess.run) -> bool:
    try:
        return run(["schtasks", "/Query", "/TN", task], capture_output=True, text=True,
                   errors="replace").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _replace_admin_task(name: str, args: list, first, remove: bool, run=subprocess.run):
    """The task exists but this (normal) account could not replace or remove it: it was registered from an
    Administrator terminal, so Administrators own it and the account may only read it. Delete it through one
    UAC prompt, then register the new task as this account (so it never needs administrator rights again).
    Returns the result to report, shaped like subprocess.run's."""
    task = TASK_PREFIX + name
    said = (first.stdout or first.stderr or "").strip()
    print("schtasks said: %s\nThe existing task '%s' was registered from an Administrator terminal, so your "
          "normal account can't change it. Windows asks for administrator rights once to delete it%s."
          % (said, task, "" if remove else "; the new task is then registered as your own account"))
    rc, text = C.run_elevated(["schtasks", "/Delete", "/F", "/TN", task], run)
    if rc != 0:
        msg = ("The old task was not deleted (%s). Nothing was changed. To do it by hand: open PowerShell as "
               "administrator, run  schtasks /Delete /F /TN \"%s\"  then run this command again from a normal "
               "terminal." % (text or "schtasks exited %d" % rc, task))
        return type("R", (), {"returncode": rc or 1, "stdout": msg, "stderr": ""})()
    if remove:
        return type("R", (), {"returncode": 0, "stdout": text or "removed", "stderr": ""})()
    return run(args, capture_output=True, text=True, errors="replace")


def login_task(name: str, remove: bool, run=subprocess.run) -> int:
    if not remove:
        C.refuse_elevated("mcp login-task")
    if os.name != "nt":
        print("Start `%s mcp serve %s` at login with your system's own service manager (a systemd user unit "
              "or a launchd agent); Gnomonkit registers a login task on Windows only." % (C.python_name(), name))
        return 2
    C.require_tty("yes", "%s the login task '%s%s'? Type yes: " % ("Remove" if remove else "Register",
                                                                   TASK_PREFIX, name))
    xml = None
    why = C.scheduler_refusal() if run is subprocess.run else ""
    if why:
        print("The login task was not changed: %s" % why, file=sys.stderr)
        return 1
    if remove:
        args = ["schtasks", "/Delete", "/F", "/TN", TASK_PREFIX + name]
    else:
        os.makedirs(record_dir(), exist_ok=True)
        xml = os.path.join(record_dir(), "%s.task.xml" % name)
        with open(xml, "w", encoding="utf-16") as fh:            # Task Scheduler reads UTF-16 XML
            fh.write(task_xml(name))
        args = ["schtasks", "/Create", "/F", "/TN", TASK_PREFIX + name, "/XML", xml]
    try:
        r = run(args, capture_output=True, text=True, errors="replace")
        if r.returncode != 0 and _task_exists(TASK_PREFIX + name, run):
            r = _replace_admin_task(name, args, r, remove, run)
    finally:
        if xml:
            try:
                os.remove(xml)
            except OSError:
                pass
    print((r.stdout or r.stderr or "").strip())
    if r.returncode == 0 and not remove:
        print("It starts at each login with no time limit, keeps running on battery, and is started again a "
              "minute after a failed start. `mcp serve` restarts the server itself when it exits.")
    return 0 if r.returncode == 0 else 1


# ---- the command ---------------------------------------------------------------------------------
def register(sub) -> None:
    p = sub.add_parser("mcp", help="one shared copy of a stateless MCP server per machine (status, serve, relay)",
                       description=__doc__.split("\n\n")[0])
    s = p.add_subparsers(dest="mcp_cmd", required=True)
    st = s.add_parser("status", help="each listed server: shared copy up, copies running now")
    st.add_argument("--json", action="store_true")
    st.add_argument("--candidates", action="store_true", help="instead: every stdio MCP server command running "
                    "more than once (one per session), with copies, memory and whether mcp.toml lists it")
    st.set_defaults(func=cmd_status)
    sv = s.add_parser("serve", help="run the shared copy of NAME (foreground)")
    sv.add_argument("name")
    sv.set_defaults(func=cmd_serve)
    rl = s.add_parser("relay", help="for a session's MCP config: relay to the shared copy, else run the server")
    rl.add_argument("name")
    rl.set_defaults(func=cmd_relay)
    cf = s.add_parser("config", help="the MCP config entry and `claude mcp add` line that run the relay for NAME")
    cf.add_argument("name")
    cf.add_argument("--json", action="store_true", help="print only the .mcp.json entry")
    cf.set_defaults(func=cmd_config)
    lt = s.add_parser("login-task", help="start `serve NAME` at login (Windows; terminal only)")
    lt.add_argument("name")
    lt.add_argument("--remove", action="store_true")
    lt.set_defaults(func=cmd_login_task)


def cmd_candidates(args) -> int:
    from . import ram
    rows = candidates(ram.processes(), servers())
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("no MCP server command runs more than once")
        return 0
    print("MCP server commands running more than once (copies, memory with what each started):")
    for r in rows:
        print("  x%-3d %7.0f MB  %s" % (r["copies"], r["bytes"] / 2 ** 20, r["command"][:90]))
        if r["listed"]:
            print("  %s listed in mcp.toml as %s: a config still starts it directly; point it at "
                  "`gnomonkit mcp relay %s`" % (" " * 17, r["listed"], r["listed"]))
        else:
            print("  %s not in mcp.toml: if it keeps no per-session state, list it to run one shared copy "
                  "(docs/RAM.md)" % (" " * 17))
    return 0


def cmd_status(args) -> int:
    if getattr(args, "candidates", False):
        return cmd_candidates(args)
    rows = status()
    fix = launcher_repair()
    if fix and not args.json:
        print(fix)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("no servers listed in %s: nothing is shared (see `gnomonkit mcp --help`)" % config_path())
        return 0
    for r in rows:
        print("\n".join(status_lines(r)))
    return 0


def cmd_serve(args) -> int:
    spec = server(args.name)
    if health(read_record(args.name)):
        print("a shared %s server is already running; this one is not needed" % args.name)
        return 0                         # not a failure: a login task must not restart over a running copy
    return serve(args.name, spec, ready=lambda rec: print("serving %s at %s" % (args.name, rec["url"]), flush=True))


def cmd_config(args) -> int:
    server(args.name)
    entry = relay_entry(args.name)
    if args.json:
        print(json.dumps({"mcpServers": {args.name: entry}}, indent=2))
        return 0
    if not stable_script().endswith("gnomonkit_launch.py"):
        print("note: there is no launcher yet, so this names the core plugin's versioned folder and stops working "
              "at the next plugin update; run `%s` first" % C.command_line("install-launcher"))
    words = [entry["command"]] + entry["args"]
    print("user scope: claude mcp add %s --scope user -- %s"
          % (args.name, " ".join('"%s"' % w if " " in w else w for w in words)))
    print(".mcp.json:  %s" % json.dumps({args.name: entry}))
    return 0


def cmd_relay(args) -> int:
    return relay(args.name, servers().get(args.name))


def cmd_login_task(args) -> int:
    server(args.name)
    return login_task(args.name, args.remove)
