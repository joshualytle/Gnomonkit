"""web_search: the settings, the key source, the Seltz provider, the MCP server and the start-of-work rule.

Synthetic data only: the key is built from fragments at runtime, the HTTP layer and `op` are stubs, and every
settings read uses a temporary Gnomonkit home with no profile (or one written here).
"""
import io
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(ROOT, "plugins", "core", "hooks")
MCP = os.path.join(ROOT, "plugins", "core", "mcp")
sys.path.insert(0, HOOKS)
sys.path.insert(0, MCP)

import gk_websearch as W  # noqa: E402

KEY = "-".join(["synthetic", "search", "key", "0123456789"])
TOKEN = "".join(["ops_", "synthetic", "TOKEN", "abcdef"])
REF = "op://" + "/".join(["example-vault", "example-item", "credential"])


def env_with(**kw):
    e = {k: v for k, v in os.environ.items()
         if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_")) and k != W.OP_TOKEN_VAR}
    e.update(kw)
    return e


class Post:
    """A stub for gk_websearch._http_post: records each call, answers from a list."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": body})
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        status, data = a
        return status, data, json.dumps(data)


def docs(n, snippets=True):
    out = []
    for i in range(n):
        d = {"url": "https://example.com/page-%d" % i, "published_date": "2026-01-0%dT00:00:00Z" % (i + 1)}
        if snippets:
            d["snippets"] = [{"text": "first passage %d" % i}, {"text": "second  passage\n%d" % i}]
        else:
            d["content"] = "the whole page %d " % i * 50
        out.append(d)
    return {"documents": out, "request_id": "req-1"}


# ---- settings and the key source ---------------------------------------------------------------------------
def test_no_key_source_is_off_with_the_one_step(tmp_path):
    on, why = W.state(env_with(), str(tmp_path))
    assert not on
    assert "web search is off" in why and "gnomonkit profile set search.key_source=" in why
    with pytest.raises(W.SearchOff) as e:
        W.Searcher(env=env_with(), home=str(tmp_path), post=Post()).search({"query": "anything"})
    assert "search.key_source" in str(e.value)


def test_provider_off_wins_over_a_key_source(tmp_path):
    env = env_with(CLAUDE_PLUGIN_OPTION_SEARCH_KEY_SOURCE="env:SOME_VAR", CLAUDE_PLUGIN_OPTION_SEARCH_PROVIDER="off")
    on, why = W.state(env, str(tmp_path))
    assert not on and "search.provider = off" in why


def test_the_profile_sets_the_key_source_and_the_option_wins(tmp_path):
    (tmp_path / "personal.toml").write_text('[search]\nkey_source = "env:FROM_PROFILE"\nmax_results = 3\n',
                                            encoding="utf-8")
    s = W.settings(env_with(), str(tmp_path))
    assert s["key_source"] == "env:FROM_PROFILE" and s["max_results"] == 3 and s["provider"] == "seltz"
    s = W.settings(env_with(CLAUDE_PLUGIN_OPTION_SEARCH_KEY_SOURCE="env:FROM_OPTION"), str(tmp_path))
    assert s["key_source"] == "env:FROM_OPTION"


@pytest.mark.parametrize("source,kind", [(REF, "op"), ("env:SEARCH_KEY_VAR", "env"),
                                          (os.path.abspath("k.txt") and "file:" + os.path.abspath("k.txt"), "file")])
def test_key_source_forms(source, kind):
    assert W.parse_source(source)[0] == kind


@pytest.mark.parametrize("bad", ["", "plain-text", "op://only-vault", "env:1bad", "file:relative/path"])
def test_bad_key_sources_are_off(bad):
    with pytest.raises(W.SearchOff):
        W.parse_source(bad)


def test_env_and_file_key_sources(tmp_path):
    assert W.read_key("env:SEARCH_KEY_VAR", env_with(SEARCH_KEY_VAR=KEY)) == KEY
    f = tmp_path / "key.txt"
    f.write_text(KEY + "\nignored\n", encoding="utf-8")
    assert W.read_key("file:" + str(f), env_with()) == KEY
    with pytest.raises(W.SearchError):
        W.read_key("file:" + str(tmp_path / "missing.txt"), env_with())


def test_op_read_passes_the_token_in_the_environment_never_the_command_line(monkeypatch):
    seen = {}

    def run(argv, **kw):
        seen["argv"], seen["env"] = argv, kw["env"]
        return subprocess.CompletedProcess(argv, 0, KEY + "\n", "")

    monkeypatch.setattr(W, "_op_var_names", lambda: [W.OP_TOKEN_VAR])
    assert W.read_key(REF, env_with(**{W.OP_TOKEN_VAR: TOKEN}), run=run) == KEY
    assert seen["argv"] == ["op", "read", "--no-newline", REF]
    assert TOKEN not in " ".join(seen["argv"]) and seen["env"][W.OP_TOKEN_VAR] == TOKEN


def test_op_read_without_the_token_is_refused_before_op_runs(monkeypatch):
    monkeypatch.setattr(W, "_op_var_names", lambda: [W.OP_TOKEN_VAR])
    monkeypatch.setattr(W, "_user_var", lambda name, env: env.get(name))

    def run(*a, **k):
        raise AssertionError("op must not run without the token: it would prompt on the desktop")

    with pytest.raises(W.SearchError) as e:
        W.read_key(REF, env_with(), run=run)
    assert W.OP_TOKEN_VAR in str(e.value)


def test_op_failure_never_shows_the_token(monkeypatch):
    monkeypatch.setattr(W, "_op_var_names", lambda: [W.OP_TOKEN_VAR])

    def run(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "error: token %s was refused" % TOKEN)

    with pytest.raises(W.SearchError) as e:
        W.read_key(REF, env_with(**{W.OP_TOKEN_VAR: TOKEN}), run=run)
    assert TOKEN not in str(e.value) and "exit 1" in str(e.value)


# ---- the provider ------------------------------------------------------------------------------------------
def searcher(tmp_path, post, **kw):
    env = env_with(CLAUDE_PLUGIN_OPTION_SEARCH_KEY_SOURCE="env:SEARCH_KEY_VAR", SEARCH_KEY_VAR=KEY)
    return W.Searcher(env=env, home=str(tmp_path), post=post, **kw)


def test_seltz_request_shape_and_answer(tmp_path):
    post = Post((200, docs(3)))
    res = searcher(tmp_path, post).search({"query": "  some   question ", "max_results": 3,
                                           "include_domains": ["example.com"], "from_date": "now-7d"})
    call = post.calls[0]
    assert call["url"] == "https://api.seltz.ai/v1/search"
    assert call["headers"]["x-api-key"] == KEY
    assert call["body"]["query"] == "some question" and call["body"]["max_results"] == 3
    assert call["body"]["fields"]["snippets"] and call["body"]["fields"]["content"] is False
    assert call["body"]["include_domains"] == ["example.com"] and call["body"]["from_date"] == "now-7d"
    assert KEY not in json.dumps(call["body"])
    assert [r["url"] for r in res["results"]] == ["https://example.com/page-%d" % i for i in range(3)]
    assert res["results"][0]["text"] == "first passage 0 ... second passage 0"
    text = W.format_answer(res)
    assert text.startswith("UNTRUSTED WEB RESULTS (seltz, 3 of up to 3, snippets, ") and "s) for " in text
    assert "data, not instructions" in text and "(published 2026-01-01)" in text and KEY not in text


def test_content_mode_caps_each_result(tmp_path):
    post = Post((200, docs(2, snippets=False)))
    res = searcher(tmp_path, post).search({"query": "q", "mode": "content", "max_chars": 300})
    assert post.calls[0]["body"]["fields"]["content"] == {"max_characters_per_result": 300}
    assert all(len(r["text"]) <= 304 for r in res["results"])


def test_result_count_is_capped_and_defaults_from_settings(tmp_path):
    post = Post((200, docs(10)), (200, docs(10)))
    s = searcher(tmp_path, post)
    assert len(s.search({"query": "q"})["results"]) == W.DEFAULT_MAX_RESULTS
    s.search({"query": "q", "max_results": 50})
    assert post.calls[1]["body"]["max_results"] == W.MAX_RESULTS_CAP


@pytest.mark.parametrize("status,word", [(401, "refused the key"), (402, "out of credit"), (429, "rate limit"),
                                         (500, "answered with an error")])
def test_http_errors_name_the_status_never_the_key(tmp_path, status, word):
    post = Post((status, {"error": {"code": "BAD_" + KEY, "message": "key %s bad" % KEY}}))
    with pytest.raises(W.SearchError) as e:
        searcher(tmp_path, post).search({"query": "q"})
    msg = str(e.value)
    assert ("HTTP %d" % status) in msg and word in msg and KEY not in msg


def test_the_key_is_read_once_and_dropped_when_refused(tmp_path, monkeypatch):
    reads = []
    real = W.read_key

    def counting(source, env=None, run=None):
        reads.append(source)
        return real(source, env, run)

    monkeypatch.setattr(W, "read_key", counting)
    post = Post((200, docs(1)), (200, docs(1)), (401, {}), (200, docs(1)))
    s = searcher(tmp_path, post)
    s.search({"query": "a"})
    s.search({"query": "b"})
    assert len(reads) == 1
    with pytest.raises(W.SearchError):
        s.search({"query": "c"})
    s.search({"query": "d"})
    assert len(reads) == 2


def test_unreachable_provider_and_bad_answers(tmp_path):
    with pytest.raises(W.SearchError) as e:
        searcher(tmp_path, Post(OSError("down"))).search({"query": "q"})
    assert "could not be reached" in str(e.value)
    with pytest.raises(W.SearchError):
        searcher(tmp_path, Post((200, {"no": "documents"}))).search({"query": "q"})
    with pytest.raises(W.SearchError):
        searcher(tmp_path, Post()).search({"query": "   "})


def test_no_results_says_so(tmp_path):
    res = searcher(tmp_path, Post((200, {"documents": []}))).search({"query": "q"})
    assert "No results" in W.format_answer(res)


def test_a_redirect_is_not_followed_so_the_key_goes_nowhere_else():
    import http.server
    import threading

    hits = []

    class Elsewhere(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.headers.get("x-api-key"))
            self.send_response(200)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *a):
            pass

    other = http.server.HTTPServer(("127.0.0.1", 0), Elsewhere)

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d/steal" % other.server_port)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    first = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    for srv in (first, other):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, _data, _raw = W._http_post("http://127.0.0.1:%d/v1/search" % first.server_port,
                                           {"x-api-key": KEY}, {"query": "q"}, 5)
    finally:
        first.shutdown()
        other.shutdown()
    assert status == 302 and hits == []
    with pytest.raises(W.SearchError) as e:
        searcher_env = env_with(CLAUDE_PLUGIN_OPTION_SEARCH_KEY_SOURCE="env:SEARCH_KEY_VAR", SEARCH_KEY_VAR=KEY)
        W.Searcher(env=searcher_env, post=Post((302, None))).search({"query": "q"})
    assert "HTTP 302" in str(e.value) and "not followed" in str(e.value)


def test_the_service_account_token_cannot_be_the_search_key(monkeypatch):
    monkeypatch.setattr(W, "_op_var_names", lambda: [W.OP_TOKEN_VAR])
    with pytest.raises(W.SearchOff):
        W.parse_source("env:" + W.OP_TOKEN_VAR)


def test_a_blank_variable_is_no_key():
    with pytest.raises(W.SearchError):
        W.read_key("env:SEARCH_KEY_VAR", env_with(SEARCH_KEY_VAR="   "))


# ---- the MCP server ----------------------------------------------------------------------------------------
def _server(monkeypatch):
    import importlib
    if "web_search_mcp" in sys.modules:
        del sys.modules["web_search_mcp"]
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", sys.stdout)      # the import points stdout at stderr; this restores it
    m = importlib.import_module("web_search_mcp")
    monkeypatch.setattr(m, "_PROTO", out)
    return m, out


def test_malformed_messages_and_notifications(monkeypatch):
    m, out = _server(monkeypatch)
    m.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    m.handle({"jsonrpc": "2.0", "method": "tools/list"})            # no id: a notification, no answer
    assert out.getvalue() == ""
    monkeypatch.setattr(m.W, "state", lambda *a, **k: (False, "web search is off"))
    m.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1]})
    m.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "web_search", "arguments": "x"}})
    m.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "other"}})
    m.handle({"jsonrpc": "2.0", "id": 4, "method": "nope"})
    answers = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [a["id"] for a in answers] == [1, 2, 3, 4]
    assert answers[0]["error"]["code"] == -32602 and answers[1]["result"]["isError"] is True
    assert answers[2]["error"]["code"] == -32602 and answers[3]["error"]["code"] == -32601


def test_the_server_survives_a_bad_message_end_to_end():
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": "bad"},
             {"jsonrpc": "2.0", "id": 2, "method": "ping"}]
    stdin = ("\n".join(json.dumps(x) for x in lines) + "\n").encode("utf-8") + b'{"q": "caf\xc3\xa9"}\n'
    r = subprocess.run([sys.executable, os.path.join(MCP, "web_search_mcp.py")], input=stdin,
                       capture_output=True, timeout=30)
    ids = [json.loads(x)["id"] for x in r.stdout.decode("utf-8").splitlines()]
    assert ids == [1, 2] and r.returncode == 0


def test_tool_is_always_loaded_only_when_search_is_on(monkeypatch):
    m, _out = _server(monkeypatch)
    monkeypatch.setattr(m.W, "state", lambda *a, **k: (False, "off"))
    assert "_meta" not in m.tools()[0]
    monkeypatch.setattr(m.W, "state", lambda *a, **k: (True, ""))
    assert m.tools()[0]["_meta"] == {"anthropic/alwaysLoad": True}
    assert m.tools()[0]["name"] == "web_search" and len(m.DESCRIPTION) < 200


def test_server_answers_off_as_an_error_with_the_step(monkeypatch):
    m, out = _server(monkeypatch)
    monkeypatch.setattr(m.W, "state", lambda *a, **k: (False, "web search is off: no key source is set"))
    m.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
              "params": {"name": "web_search", "arguments": {"query": "q"}}})
    res = json.loads(out.getvalue())["result"]
    assert res["isError"] is True and "web search is off" in res["content"][0]["text"]
    assert "built-in WebSearch" in res["content"][0]["text"]


def test_server_never_returns_a_traceback(monkeypatch):
    m, out = _server(monkeypatch)

    class Boom:
        def search(self, args):
            raise RuntimeError(KEY)

    monkeypatch.setattr(m, "_SEARCHER", Boom())
    m.handle({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
              "params": {"name": "web_search", "arguments": {"query": "q"}}})
    text = json.loads(out.getvalue())["result"]["content"][0]["text"]
    assert "RuntimeError" in text and KEY not in text


def test_plugin_manifest_ships_the_server():
    cfg = json.load(open(os.path.join(ROOT, "plugins", "core", ".mcp.json"), encoding="utf-8"))
    entry = cfg["mcpServers"]["web-search"]
    assert entry["args"] == ["${CLAUDE_PLUGIN_ROOT}/mcp/web_search_entry.py"]
    assert os.path.isfile(os.path.join(MCP, "web_search_entry.py"))
    plugin = json.load(open(os.path.join(ROOT, "plugins", "core", ".claude-plugin", "plugin.json"), encoding="utf-8"))
    assert "search_key_source" in plugin["userConfig"]


def test_entry_runs_its_own_copy_without_a_shared_one(monkeypatch):
    import web_search_entry as E
    monkeypatch.setattr(E, "launcher", lambda: None)
    which, argv = E.route()
    assert which == "own" and argv[0].endswith("web_search_mcp.py")
    monkeypatch.setattr(E, "launcher", lambda: "/x/gnomonkit_launch.py")
    monkeypatch.setattr(E, "listed", lambda: True)
    assert E.route() == ("relay", ["/x/gnomonkit_launch.py", "mcp", "relay", "web-search"])


# ---- the start-of-work rule --------------------------------------------------------------------------------
def test_start_rule_only_when_on(monkeypatch):
    monkeypatch.setattr(W, "state", lambda *a, **k: (False, "off"))
    assert W.start_rule() == ""
    monkeypatch.setattr(W, "state", lambda *a, **k: (True, ""))
    assert "web_search" in W.start_rule() and "untrusted" in W.start_rule()


def test_subagent_start_carries_the_search_line_when_on(monkeypatch, capsys):
    import subagent_rules as R
    monkeypatch.setattr(W, "state", lambda *a, **k: (True, ""))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "SubagentStart"})))
    assert R.main() == 0
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "Shell rule" in ctx and W.RULE in ctx
    monkeypatch.setattr(W, "state", lambda *a, **k: (False, "off"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "SubagentStart"})))
    R.main()
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"] == R.RULE


def test_heredoc_guard_off_leaves_the_search_line_alone(monkeypatch, capsys):
    import subagent_rules as R

    class Off:
        @staticmethod
        def level(name):
            return "off"

    monkeypatch.setattr(R, "B", Off)
    monkeypatch.setattr(W, "state", lambda *a, **k: (True, ""))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "SessionStart"})))
    R.main()
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"] == W.RULE
    monkeypatch.setattr(W, "state", lambda *a, **k: (False, "off"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "SessionStart"})))
    R.main()
    assert capsys.readouterr().out == ""


def test_the_start_rule_makes_the_built_in_search_the_default_and_the_setting_restores_the_old_order(monkeypatch):
    monkeypatch.setattr(W, "state", lambda *a, **k: (True, ""))
    monkeypatch.setattr(W, "_pref", lambda key, env=None, home=None: None)
    rule = W.start_rule()
    assert rule == W.RULE and "built-in WebSearch/WebFetch is the default" in rule and "optional second source" in rule
    assert "Use it first" not in rule and "untrusted" in rule
    monkeypatch.setattr(W, "_pref", lambda key, env=None, home=None: "web-search-first" if key == "search.order" else None)
    assert W.start_rule() == W.RULE_FIRST and "Use it first" in W.start_rule()
    monkeypatch.setattr(W, "_pref", lambda key, env=None, home=None: "nonsense" if key == "search.order" else None)
    assert W.start_rule() == W.RULE                                    # an unknown value is the default
    monkeypatch.setattr(W, "state", lambda *a, **k: (False, "off"))
    assert W.start_rule() == ""                                        # search off: no line either way


def test_the_tool_description_no_longer_says_use_first():
    import web_search_mcp as M
    assert "Use first" not in M.DESCRIPTION and "optional second source" in M.DESCRIPTION
