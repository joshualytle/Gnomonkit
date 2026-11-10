"""gnomonkit mcp: one shared copy of a stateless stdio MCP server per machine, instead of one per session.

    gnomonkit mcp status [--json]          each server listed in mcp.toml: is the shared copy up, and how many
                                           copies of it run now
    gnomonkit mcp serve NAME               run the shared copy of NAME (foreground; the login task runs this)
    gnomonkit mcp relay NAME               what a session's MCP config runs instead of the server: relays to the
                                           shared copy when it is up, else runs the real server as before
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
(a server that needs them is not shareable).
"""
from __future__ import annotations

import http.client
import json
import os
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
LOOPBACK_ORIGINS = ("http://127.0.0.1", "http://localhost", "https://127.0.0.1", "https://localhost")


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


# ---- the shared copy ---------------------------------------------------------------------------
class Shared:
    """One child stdio server, initialised once, answering many HTTP clients."""

    def __init__(self, name: str, spec: dict, popen=subprocess.Popen):
        self.name = name
        self.child = popen(spec["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=_child_env(spec), cwd=spec.get("cwd"),
                           creationflags=NO_WINDOW)
        self.lock = threading.Lock()
        self.next_id = 0
        self.waiting: dict = {}             # child id -> [event, response]
        self.by_client: dict = {}           # (session, client id) -> child id, for cancellations
        self.sessions: set = set()
        self.alive = True
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        init = self.call({"jsonrpc": "2.0", "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "gnomonkit-mcp-shared", "version": C.core_version()}}}, timeout=60)
        if not init or "result" not in init:
            self.close()
            raise C.CommandError("the server did not answer initialize: %s" % json.dumps(init)[:300], 1)
        self.init_result = init["result"]
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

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



# ---- HTTP: streamable HTTP, JSON responses only ------------------------------------------------
def _origin_ok(origin: str | None) -> bool:
    if not origin:
        return True                                      # not a browser
    o = origin.strip().lower().rstrip("/")
    return any(o == p or o.startswith(p + ":") for p in LOOPBACK_ORIGINS)


def make_server(shared: Shared, token: str, port: int = 0):
    """A ThreadingHTTPServer on 127.0.0.1 answering for `shared`. Not started."""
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
                self._reply(200, {"name": shared.name, "alive": shared.alive, "pid": os.getpid(),
                                  "child": shared.child.pid, "sessions": len(shared.sessions)})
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


def serve(name: str, spec: dict, ready=None, stop: threading.Event | None = None) -> int:
    """Run the shared copy until the child exits (or `stop` is set). Writes the record while it runs."""
    shared = Shared(name, spec)
    token = secrets.token_urlsafe(32)
    httpd = make_server(shared, token)
    port = httpd.server_address[1]
    rec = {"name": name, "port": port, "token": token, "pid": os.getpid(), "child": shared.child.pid,
           "url": "http://127.0.0.1:%d/mcp" % port, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    C.atomic_write(record_path(name), json.dumps(rec, indent=1))
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    if ready:
        ready(rec)
    try:
        while shared.alive and not (stop and stop.is_set()):
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
        shared.close()
        cur = read_record(name)
        if cur and cur.get("pid") == os.getpid() and cur.get("port") == port:
            try:
                os.remove(record_path(name))
            except OSError:
                pass
    return 0 if (stop and stop.is_set()) else 1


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


class Relay:
    """stdin lines -> POST /mcp -> stdout lines, one thread per request so slow tool calls do not queue."""

    def __init__(self, rec: dict, out):
        self.rec, self.out = rec, out
        self.session = None
        self.lock = threading.Lock()
        self.first = threading.Event()            # requests wait until initialize has given a session id

    def _write(self, msg) -> None:
        with self.lock:
            self.out.write((json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8"))
            self.out.flush()

    def post(self, msg) -> None:
        mid = msg.get("id") if isinstance(msg, dict) else None
        is_init = isinstance(msg, dict) and msg.get("method") == "initialize"
        if not is_init:
            self.first.wait(30)
        headers = {"Authorization": "Bearer " + self.rec["token"], "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        try:
            conn = http.client.HTTPConnection("127.0.0.1", int(self.rec["port"]), timeout=REQUEST_TIMEOUT_S + 30)
            conn.request("POST", "/mcp", body=json.dumps(msg).encode("utf-8"), headers=headers)
            r = conn.getresponse()
            data = r.read()
            if is_init and r.getheader("Mcp-Session-Id"):
                self.session = r.getheader("Mcp-Session-Id")
            conn.close()
            if r.status == 202 or not data:
                return
            for answer in _answers(data, r.getheader("Content-Type") or ""):
                self._write(answer)
        except (OSError, ValueError, http.client.HTTPException) as e:
            if mid is not None:
                self._write({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32603, "message": "the shared server could not be reached (%s)" % e.__class__.__name__}})
        finally:
            if is_init:
                self.first.set()

    def run(self, inp) -> int:
        threads = []
        for raw in iter(inp.readline, b""):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            t = threading.Thread(target=self.post, args=(msg,), daemon=True)
            t.start()
            threads.append(t)
            threads = [x for x in threads if x.is_alive()]
        for t in threads:
            t.join(5)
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


def relay(name: str, spec: dict | None, inp=None, out=None, run=subprocess.call) -> int:
    rec = read_record(name)
    if health(rec):
        return Relay(rec, out or sys.stdout.buffer).run(inp or sys.stdin.buffer)
    if spec is None:
        sys.stderr.write("gnomonkit mcp relay: no shared %s server is running and %s has no [servers.%s] "
                         "command to fall back to\n" % (name, config_path(), name))
        return 1
    return run(spec["command"], env=_child_env(spec), cwd=spec.get("cwd"))    # this session's own copy


# ---- status -------------------------------------------------------------------------------------
def copies(spec: dict, procs: list) -> list:
    """The processes running this server's command: every word of the command after the interpreter
    appears in the command line (case-insensitive), and not the relay or the shared copy itself."""
    words = [os.path.basename(w).lower() for w in spec["command"][1:] if w and not w.startswith("-")] \
        or [os.path.basename(spec["command"][0]).lower()]
    out = []
    for p in procs:
        cmd = str(p.get("cmd") or "").lower()
        if "gnomonkit" in cmd and (" mcp relay " in cmd or " mcp serve " in cmd):
            continue
        if all(w in cmd for w in words):
            out.append(p)
    return out


def status(procs=None) -> list:
    if procs is None:
        from . import ram
        procs = ram.processes()
    rows = []
    for name, spec in sorted(servers().items()):
        rec = read_record(name)
        up = health(rec)
        found = copies(spec, procs)
        rows.append({"name": name, "shared": up, "url": rec.get("url") if up and rec else None,
                     "copies": len(found), "bytes": sum(p.get("bytes", 0) for p in found)})
    return rows


# ---- start at login (Windows) ------------------------------------------------------------------
def stable_script() -> str:
    """What a login task or a session's MCP config should run: the launcher that `install-launcher` wrote,
    which finds the core plugin's current folder each time, else this core's own gnomonkit.py. The core
    folder's name holds its version, so a task or config that names it stops working at the next update."""
    from . import launcher
    path = os.path.join(launcher.launcher_dir(), "gnomonkit_launch.py")
    return path if os.path.isfile(path) else C.gnomonkit_script()


def task_command(name: str) -> str:
    py = sys.executable.replace("python.exe", "pythonw.exe") if sys.executable.lower().endswith("python.exe") \
        else sys.executable
    return '"%s" "%s" mcp serve %s' % (py, stable_script(), name)


def relay_entry(name: str) -> dict:
    """The MCP config entry (the .mcp.json shape) that runs the relay for NAME."""
    return {"command": C.python_name(), "args": [stable_script(), "mcp", "relay", name]}


def login_task(name: str, remove: bool, run=subprocess.run) -> int:
    if os.name != "nt":
        print("Start `%s mcp serve %s` at login with your system's own service manager (a systemd user unit "
              "or a launchd agent); Gnomonkit registers a login task on Windows only." % (C.python_name(), name))
        return 2
    C.require_tty("yes", "%s the login task '%s%s'? Type yes: " % ("Remove" if remove else "Register",
                                                                   TASK_PREFIX, name))
    if remove:
        args = ["schtasks", "/Delete", "/F", "/TN", TASK_PREFIX + name]
    else:
        args = ["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/RL", "LIMITED", "/TN", TASK_PREFIX + name,
                "/TR", task_command(name)]
    r = run(args, capture_output=True, text=True, errors="replace")
    print((r.stdout or r.stderr or "").strip())
    return 0 if r.returncode == 0 else 1


# ---- the command ---------------------------------------------------------------------------------
def register(sub) -> None:
    p = sub.add_parser("mcp", help="one shared copy of a stateless MCP server per machine (status, serve, relay)",
                       description=__doc__.split("\n\n")[0])
    s = p.add_subparsers(dest="mcp_cmd", required=True)
    st = s.add_parser("status", help="each listed server: shared copy up, copies running now")
    st.add_argument("--json", action="store_true")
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


def cmd_status(args) -> int:
    rows = status()
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("no servers listed in %s: nothing is shared (see `gnomonkit mcp --help`)" % config_path())
        return 0
    for r in rows:
        state = "shared copy up at %s" % r["url"] if r["shared"] else "no shared copy running"
        print("%-20s %s; %d cop%s running (%.0f MB)" % (r["name"], state, r["copies"],
                                                       "y" if r["copies"] == 1 else "ies", r["bytes"] / 2 ** 20))
        if r["shared"] and r["copies"] > 1:
            print("%-20s more than one copy: a session config still starts it directly; point it at "
                  "`gnomonkit mcp relay %s`" % ("", r["name"]))
    return 0


def cmd_serve(args) -> int:
    spec = server(args.name)
    if health(read_record(args.name)):
        raise C.CommandError("a shared %s server is already running" % args.name, 1)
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
