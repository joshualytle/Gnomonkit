"""#855: game mode keeps local models off the GPU, end to end, against a fake Ollama-style server on loopback.

1. Every local-model call site in the repository goes through the one gate (gk_localgate, or the supply-chain
   plugin's same-rule copy): a scan of the source fails on any request to a model endpoint, or any local-agent
   command, in a function that does not ask the gate first.
2. While game mode is on the memory watch unloads what the server holds on the GPU, and on every later reading
   unloads a model that came back, naming who asked for it.
3. The status line claims "none is loaded on the GPU" only after a /api/ps read showed nothing left.
4. The release check's scorer is covered by test_release_triage_gpu.py, which stays with the private release
   pipeline because the scorer does.

No test talks to a real model server: the server is a stub on a free loopback port. Names are made up.
"""
from __future__ import annotations

import ast
import json
import os
import re
import sys
import threading
import time
import http.server
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, CORE / "hooks", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _gamemode as G  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402

NOW = 2_000_000_000.0
FULL = {"name": "ExampleGame.exe", "fullscreen": True, "quns": 1}


# ---- the fake model server ----------------------------------------------------------------------------------
class FakeOllama:
    """/api/ps lists `models`; POST /api/generate with keep_alive 0 drops one; any other generate "loads" it."""

    def __init__(self):
        self.models, self.calls, self.stuck = [], [], False     # stuck: an unload answers but frees nothing
        owner = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body):
                data = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                owner.calls.append(("GET", self.path, None))
                self._send({"models": list(owner.models)} if self.path == "/api/ps" else {"models": []})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                owner.calls.append(("POST", self.path, body))
                if body.get("keep_alive") == 0:
                    if owner.stuck:
                        return self._send({"done": True, "done_reason": "unload"})
                    owner.models = [m for m in owner.models if m["model"] != body.get("model")]
                    return self._send({"done": True, "done_reason": "unload"})
                owner.load(body.get("model") or "example-model:3b")
                self._send({"response": "1|5|plain", "done": True})

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def load(self, name, vram=3 * 1024 ** 3):
        if not any(m["model"] == name for m in self.models):
            self.models.append({"name": name, "model": name, "size_vram": vram})

    def posts(self, keep_alive=None):
        return [c for c in self.calls if c[0] == "POST" and (keep_alive is None or c[2].get("keep_alive") == keep_alive)]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def ollama():
    srv = FakeOllama()
    yield srv
    srv.close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    monkeypatch.delenv("GNOMONKIT_GAME_LOCAL_MODELS", raising=False)
    return tmp_path / "gk"


class ServerProbe:
    """A desktop showing a full-screen game; the model server reads go to the fake server for real."""

    def __init__(self, asker=("example-scorer",)):
        self.asker = list(asker)

    def foreground(self):
        return FULL

    def launcher(self, names):
        return ""

    def process_names(self):
        return []

    def library_roots(self, extra=()):
        return list(extra)

    def process_paths(self):
        return []

    def load(self, cfg):
        return None

    def loaded_models(self, server):
        return G.loaded_models(server)

    def unload_models(self, server):
        return G.unload_models(server)

    def model_clients(self, server):
        return list(self.asker)


def gcfg(server):
    c = G.defaults()
    c.update(window_alone=True, model_server=server)
    return c


def gate_on(home, monkeypatch, on=True):
    """The gate reads the state the memory watch writes; tests elsewhere switch the gate off (conftest)."""
    monkeypatch.delenv("GNOMONKIT_LOCAL_GATE", raising=False)
    d = home / "ram"
    d.mkdir(parents=True, exist_ok=True)
    (d / "game-state.json").write_text(json.dumps({"time": time.time(), "on": on, "source": "full screen: examplegame"}),
                                       encoding="utf-8")


# ---- 2. unload at the start of play, and again when a model comes back --------------------------------------
def test_game_mode_on_unloads_what_the_server_holds_and_records_it(home, ollama):
    ollama.load("example-model:7b")
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(), now=NOW, unload=True)
    assert rec["on"] and rec["unloaded"] == ["example-model:7b"] and ollama.models == []
    assert [c[2] for c in ollama.posts()] == [{"model": "example-model:7b", "keep_alive": 0}]
    assert rec["model_event"] == {"time": NOW, "kind": "game start", "models": ["example-model:7b"],
                                  "by": ["example-scorer"], "left": []}
    kept = G.read_state()
    assert kept["models_left"] == [] and kept["models_checked"] == NOW and kept["model_events"][-1]["kind"] == "game start"
    assert "model_event" not in kept                                   # this pass's event is returned, not kept


def test_a_model_that_comes_back_during_play_is_unloaded_again_naming_who_asked(home, ollama):
    G.evaluate(gcfg(ollama.url), ServerProbe(), now=NOW, unload=True)  # nothing loaded at the start
    assert ollama.posts() == []
    ollama.load("example-model:3b")                                    # a caller loads one mid-game
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(asker=["example-release-check"]), now=NOW + 60, unload=True)
    assert ollama.models == [] and len(ollama.posts(keep_alive=0)) == 1
    assert rec["model_event"]["kind"] == "came back" and rec["model_event"]["by"] == ["example-release-check"]
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(), now=NOW + 120, unload=True)   # nothing back: nothing sent
    assert "model_event" not in rec and len(ollama.posts(keep_alive=0)) == 1


def test_a_model_the_cpu_mode_runs_with_no_gpu_memory_is_left_alone(home, ollama):
    ollama.load("example-model:3b", vram=0)
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(), now=NOW, unload=True)
    assert ollama.posts() == [] and rec["models_left"] == [] and "model_event" not in rec


def test_no_server_answering_is_recorded_and_nothing_is_claimed_unchecked(home):
    rec = G.evaluate(gcfg("http://127.0.0.1:9"), ServerProbe(), now=NOW, unload=True)
    assert rec["server_answered"] is False and rec["models_left"] is None and rec["models_checked"] is None
    line = W.game_line(NOW + 60, rec, [])
    assert "does not answer" in line and "none is loaded" not in line
    rec = G.evaluate(gcfg(""), ServerProbe(), now=NOW + 1, unload=True)
    assert rec["models_checked"] is None                                # no server set: nothing read


def test_the_memory_watch_logs_each_unload():
    src = Path(W.__file__).read_text(encoding="utf-8")
    assert 'append_log("game-models.jsonl", g["model_event"]' in src


def test_netstat_lines_name_the_processes_connected_to_the_server():
    text = ("  Proto  Local Address          Foreign Address        State           PID\n"
            "  TCP    127.0.0.1:50111        127.0.0.1:11434        ESTABLISHED     4242\n"
            "  TCP    127.0.0.1:11434        127.0.0.1:50111        ESTABLISHED     77\n"
            "  TCP    [::1]:50112            [::1]:11434            ESTABLISHED     4343\n"
            "  TCP    192.0.2.5:50113        198.51.100.7:11434     ESTABLISHED     5555\n"
            "  TCP    127.0.0.1:50114        127.0.0.1:8080         ESTABLISHED     6666\n")
    assert G.clients_from_netstat(text, 11434) == [4242, 4343]
    assert G.Probe().model_clients("http://127.0.0.1:11434") == []      # conftest: live probes are off


# ---- 3. the status line says what is really on the GPU ------------------------------------------------------
def test_the_status_line_claims_nothing_on_the_gpu_only_after_a_check(home, ollama):
    rec = {"on": True, "source": "full screen: examplegame", "since": NOW - 600}
    assert "the GPU is not checked yet" in W.game_line(NOW, rec, [])
    ollama.load("example-model:7b")
    ollama.stuck = True                                                 # the unload answers "done" but frees nothing
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(), now=NOW, unload=True)
    assert rec["unloaded"] == ["example-model:7b"] and rec["models_left"] == ["example-model:7b"]
    line = W.game_line(NOW + 60, rec, [])
    assert "still on the GPU: example-model:7b" in line and "none is loaded" not in line
    ollama.stuck = False
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(), now=NOW + 60, unload=True)
    assert rec["model_event"]["kind"] == "still loaded"                 # a retry, not a model that came back
    line = W.game_line(NOW + 120, rec, [])
    assert "none is loaded on the GPU (model server checked 1 min ago)" in line and "unloaded again" not in line
    ollama.load("example-model:3b")
    rec = G.evaluate(gcfg(ollama.url), ServerProbe(asker=["example-release-check"]), now=NOW + 120, unload=True)
    line = W.game_line(NOW + 180, rec, [])
    assert "none is loaded on the GPU (model server checked 1 min ago)" in line
    assert "1 model load during play was unloaded again, asked for by example-release-check" in line


def test_the_status_line_says_when_unloading_is_switched_off(home, monkeypatch):
    monkeypatch.setattr(G, "settings", lambda: dict(G.defaults(), unload_models=False))
    line = W.game_line(NOW, {"on": True, "source": "full screen: examplegame", "since": NOW - 60,
                             "models_checked": NOW, "models_left": []}, [])
    assert "`game.unload_models` is off" in line and "none is loaded" not in line


# ---- 1. no local-model call bypasses the gate ---------------------------------------------------------------
MODEL_ENDPOINTS = re.compile(r"/api/(generate|chat|embed|embeddings)\b|/v1/(chat/)?completions\b", re.I)
GATE_CALLS = {"allowed", "skipped", "hold", "local_model_hold", "local_command_hold", "game_hold"}
# Functions that start a configured local agent or scorer command (its model's GPU use cannot be limited here).
COMMAND_SITES = {
    ("plugins/interjector/interjector/wakedigest.py", "headline"),
    ("scripts/release_triage.py", "ask_command"),
}
# The release scorer is not published: its sites are required only where its file is present.
PRIVATE_SITE_FILES = {"scripts/release_triage.py"}


def _present(rel):
    return rel not in PRIVATE_SITE_FILES or (ROOT / rel).is_file()


def _sources():
    for top in ("plugins", "scripts"):
        for f in sorted((ROOT / top).rglob("*.py")):
            rel = f.relative_to(ROOT).as_posix()
            if f.name.startswith("test_") or "/tests/" in rel or "/node_modules/" in rel:
                continue
            yield rel, f


def _functions(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _own_nodes(fn):
    """The nodes of `fn` itself, not of functions or classes nested in it."""
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))


def _gated(fn) -> bool:
    """A gate call whose answer is used: a bare `LG.allowed()` statement that drops it does not count."""
    dropped = {id(n.value) for n in _own_nodes(fn) if isinstance(n, ast.Expr)}
    for n in _own_nodes(fn):
        if isinstance(n, ast.Call) and id(n) not in dropped:
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if name in GATE_CALLS:
                return True
    return False


def _is_unload(fn) -> bool:
    """The gate's own work: a request whose body unloads a model (keep_alive 0) loads nothing."""
    for n in _own_nodes(fn):
        if isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if isinstance(k, ast.Constant) and k.value == "keep_alive" and isinstance(v, ast.Constant) and v.value == 0:
                    return True
    return False


def model_call_sites():
    """[(file, function, gated)] for every function that names a model endpoint, and the module-level hits."""
    sites, loose = [], []
    for rel, f in _sources():
        text = f.read_text(encoding="utf-8")
        if not MODEL_ENDPOINTS.search(text) and not re.search(r"^\s*(import|from)\s+ollama\b", text, re.M):
            continue
        tree = ast.parse(text)
        if any(isinstance(n, (ast.Import, ast.ImportFrom)) and "ollama" in
               ([a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]) for n in ast.walk(tree)):
            loose.append((rel, "imports an Ollama client library"))
        in_fn = set()
        for fn in _functions(tree):
            doc = ast.get_docstring(fn, clean=False)
            own = list(_own_nodes(fn))
            in_fn.update(id(n) for n in own)
            hits = [n for n in own if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    and n.value != doc and MODEL_ENDPOINTS.search(n.value)]
            if hits:
                sites.append((rel, fn.name, _gated(fn) or _is_unload(fn)))
            # the model server's own command line (`ollama run ...`) started from a list
            for n in own:
                if (isinstance(n, (ast.List, ast.Tuple)) and n.elts and isinstance(n.elts[0], ast.Constant)
                        and str(n.elts[0].value).lower() in ("ollama", "ollama.exe") and len(n.elts) > 1
                        and isinstance(n.elts[1], ast.Constant) and n.elts[1].value in ("run", "serve", "generate")):
                    sites.append((rel, fn.name, _gated(fn)))
        mdoc = ast.get_docstring(tree, clean=False)
        for n in ast.walk(tree):                     # an endpoint outside any function: a module-level call
            if (isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in in_fn
                    and n.value != mdoc and MODEL_ENDPOINTS.search(n.value)
                    and not any(n.value == ast.get_docstring(c, clean=False) for c in ast.walk(tree)
                                if isinstance(c, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)))):
                loose.append((rel, "a model endpoint outside any function: %r" % n.value[:60]))
    return sites, loose


def test_every_local_model_request_in_the_repository_asks_the_gate_first():
    sites, loose = model_call_sites()
    found = {(f, fn) for f, fn, _ in sites}
    # The scan must find the known sites, or it proves nothing (a renamed folder, a changed pattern).
    for known in (("scripts/release_triage.py", "ask_ollama"),
                  ("plugins/interjector/hooks/ij_orchestrate.py", "ask_ollama"),
                  ("plugins/interjector/interjector/startpass.py", "ask_local"),
                  ("plugins/supply-chain/supply_chain/llm.py", "summarise"),
                  ("plugins/core/gnomonkit_cmds/_gamemode.py", "unload_models")):
        if not _present(known[0]):
            continue
        assert known in found, "the call-site scan no longer finds %s:%s" % known
    bypass = ["%s:%s" % (f, fn) for f, fn, ok in sites if not ok]
    assert not bypass, "local-model calls that do not ask gk_localgate first: %s" % ", ".join(bypass)
    assert not loose, loose


def test_every_local_agent_command_site_asks_the_gate_first():
    for rel, name in sorted(COMMAND_SITES):
        if not _present(rel):
            continue
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        fns = [fn for fn in _functions(tree) if fn.name == name]
        assert fns, "%s:%s is gone: update COMMAND_SITES" % (rel, name)
        assert all(_gated(fn) for fn in fns), "%s:%s runs a local agent without the gate" % (rel, name)


def test_the_scan_catches_a_bypass():
    tree = ast.parse("def ask(url):\n    return post(url + '/api/chat', {'model': 'm'})\n"
                     "def ok(url):\n    if not LG.allowed()[0]:\n        return ''\n    return post(url + '/API/GENERATE')\n"
                     "def unload(url, m):\n    post(url + '/api/generate', {'model': m, 'keep_alive': 0})\n"
                     "def dropped(url):\n    LG.allowed()\n    return post(url + '/api/chat')\n")
    got = {fn.name: _gated(fn) or _is_unload(fn) for fn in _functions(tree)}
    assert got == {"ask": False, "ok": True, "unload": True, "dropped": False}   # an ignored answer is no gate


def test_the_scan_catches_a_module_level_call_and_a_started_model(tmp_path, monkeypatch):
    fake = tmp_path / "plugins" / "example"
    fake.mkdir(parents=True)
    (fake / "loose.py").write_text('"""Docs may name /api/generate."""\nR = post("http://h/api/generate")\n'
                                   "def run(m):\n    subprocess.run(['ollama', 'run', m])\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    sites, loose = model_call_sites()
    assert sites == [("plugins/example/loose.py", "run", False)]
    assert len(loose) == 1 and "outside any function" in loose[0][1]
