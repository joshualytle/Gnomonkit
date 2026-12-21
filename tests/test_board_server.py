"""`dispatch board --serve`: the board over HTTP on 127.0.0.1, behind a token, with write actions.

Synthetic data only. The server is built with a fake runner and a fake collector: nothing starts, stops or
messages a real session.
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))

TOKEN = "t" * 24
BOARD = {"generated": 1000.0, "error": None, "counts": {"waiting": 0, "busy": 1, "idle": 0, "ended": 1},
         "hidden": {"empty": 0, "archived": 0}, "hosts": [], "open_work": [],
         "owner_queue": [{"ref": "acme/tools#7", "title": "Sign in", "command": "tool login", "blocked": 1,
                          "sessions": ["sub:a/b"]}],
         "sessions": [
             {"key": "k1", "name": "sub:a/b", "kind": "background", "state": "busy", "id": "bg01",
              "sessionId": "session_abc123", "cwd": "", "role": "sub", "parent": "a", "empty": False},
             {"key": "k2", "name": "sub:a/c", "kind": "background", "state": "ended", "id": "bg02",
              "sessionId": "s2", "cwd": "", "role": "sub", "parent": "a", "empty": False}]}
H = {"X-Board-Token": TOKEN}


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_DISPATCH_") or k == "GNOMONKIT_PERSONAL_PROFILE":
            monkeypatch.delenv(k, raising=False)
    import importlib
    import ij_store
    importlib.reload(ij_store)
    from interjector import boardserver
    importlib.reload(boardserver)
    calls = []

    def run(kind, argv):
        calls.append((kind, argv))
        return 0, "ok " + kind

    s = boardserver.make_server(0, run, token=TOKEN, collect=lambda: dict(BOARD))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield {"s": s, "calls": calls, "mod": boardserver, "base": f"http://127.0.0.1:{s.server_address[1]}"}
    s.shutdown()
    s.server_close()


def call(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_binds_the_loopback_address_only(srv):
    assert srv["s"].server_address[0] == "127.0.0.1"


def test_every_route_refuses_without_the_token(srv):
    b = srv["base"]
    for path in ("/", "/board.json", "/?token=wrong"):
        assert call(b + path)[0] == 401
    assert call(b + "/api/stop", "POST", {"id": "bg01"})[0] == 401
    assert call(b + "/api/stop", "POST", {"id": "bg01"}, {"X-Board-Token": "nope"})[0] == 401
    assert srv["calls"] == []


def test_a_post_takes_the_token_from_the_header_only(srv):
    code, _ = call(srv["base"] + "/api/stop?token=" + TOKEN, "POST", {"id": "bg01"})
    assert code == 401 and srv["calls"] == []


def test_board_json_and_the_page_with_the_token(srv):
    code, body = call(srv["base"] + "/board.json?token=" + TOKEN)
    assert code == 200 and json.loads(body)["owner_queue"][0]["ref"] == "acme/tools#7"
    code, page = call(srv["base"] + "/", headers=H)
    assert code == 200
    for want in ('id="newform"', 'data-act="message"', 'data-act="attach"', 'data-act="done"',
                 'data-act="copy"', 'data-act="stop" data-id="bg01"', 'data-act="archive" data-id="bg02"',
                 "https://claude.ai/code/session_abc123", "<script>"):
        assert want in page, want


def test_the_static_page_has_no_script_or_buttons():
    from interjector import board
    page = board.render(dict(BOARD))
    assert "<script" not in page and "<button" not in page and "newform" not in page


def test_actions_become_dispatch_commands(srv):
    b = srv["base"] + "/api/"
    assert call(b + "done", "POST", {"ref": "acme/tools#7"}, H)[0] == 200
    assert call(b + "stop", "POST", {"id": "bg01"}, H)[0] == 200
    assert call(b + "archive", "POST", {"id": "bg02"}, H)[0] == 200
    assert call(b + "message", "POST", {"session": "s1", "text": "hello there"}, H)[0] == 200
    assert call(b + "spawn", "POST", {"project": "proj", "role": "sub", "task": "fix it", "work": "acme/tools#9",
                                      "host": "box"}, H)[0] == 200
    assert call(b + "spawn", "POST", {"project": "proj", "task": "one off"}, H)[0] == 200
    got = srv["calls"]
    assert got[0] == ("dispatch", ["needs-owner", "done", "acme/tools#7", "--note", "cleared from the board"])
    assert got[1] == ("dispatch", ["stop", "bg01"])
    assert got[2] == ("dispatch", ["archive", "--apply", "--finished", "--only", "bg02"])
    assert got[3] == ("say", ["say", "--session", "s1", "hello there"])
    assert got[4] == ("dispatch", ["spawn", "proj", "--role", "sub", "--task", "fix it", "--work", "acme/tools#9",
                                   "--host", "box"])
    assert got[5][1][-2:] == ["--no-work", "started from the board"]


def test_new_project_becomes_a_dispatch_command(srv):
    b = srv["base"] + "/api/new-project"
    assert call(b, "POST", {"name": "gamma-app", "task": "first screen"}, H)[0] == 200
    assert call(b, "POST", {"name": "gamma-app", "task": "t", "repo": "someone/gamma-app"}, H)[0] == 200
    assert call(b, "POST", {"name": "gamma-app", "task": "t", "create_repo": False}, H)[0] == 200
    got = srv["calls"]
    assert got[0] == ("dispatch", ["new-project", "gamma-app", "--task", "first screen", "--create-repo"])
    assert got[1] == ("dispatch", ["new-project", "gamma-app", "--task", "t", "--repo", "someone/gamma-app"])
    assert got[2] == ("dispatch", ["new-project", "gamma-app", "--task", "t"])


def test_a_bad_new_project_request_runs_nothing(srv):
    b = srv["base"] + "/api/new-project"
    for body in ({}, {"name": "x"}, {"task": "t"}, {"name": "-x", "task": "t"}, {"name": "../x", "task": "t"},
                 {"name": "a b", "task": "t"}, {"name": "x", "task": "-t"}, {"name": "x", "task": "t", "repo": "--evil"},
                 {"name": "x", "task": "t", "repo": "no-slash"}, {"name": "x", "task": "t", "create_repo": "yes"},
                 {"name": "x", "task": "t", "repo": "a/b", "create_repo": True}):
        assert call(b, "POST", body, H)[0] == 400, body
    assert srv["calls"] == []


def test_bad_input_is_refused_before_anything_runs(srv):
    b = srv["base"] + "/api/"
    bad = [("stop", {"id": "--force"}), ("stop", {}), ("done", {"ref": "-x"}), ("message", {"session": "s1"}),
           ("message", {"session": "s1", "text": "x" * 5000}), ("spawn", {"project": "-p", "task": "t"}),
           ("spawn", {"project": "p", "task": "t", "role": "boss"}), ("spawn", {"project": "p"}),
           ("spawn", {"project": "p", "task": "t", "host": "--evil"}), ("nope", {})]
    for action, body in bad:
        assert call(b + action, "POST", body, H)[0] == 400, (action, body)
    assert srv["calls"] == []


def test_every_action_is_logged_without_the_token_or_message_text(srv):
    import gk_grants as GR
    call(srv["base"] + "/api/message", "POST", {"session": "s1", "text": "private words"}, H)
    call(srv["base"] + "/api/stop", "POST", {"id": "bg01"}, H)
    log = Path(GR.audit_path())
    text = log.read_text(encoding="utf-8")
    acts = [r for r in map(json.loads, text.splitlines()) if r.get("event") == "board-action"]
    assert [a["action"] for a in acts] == ["message", "stop"]
    assert TOKEN not in text and "private words" not in text and acts[0]["text_chars"] == 13


def test_a_failed_action_says_so(srv):
    srv["s"].run = lambda kind, argv: (2, "refused: grant")
    code, body = call(srv["base"] + "/api/stop", "POST", {"id": "bg01"}, H)
    assert code == 502 and json.loads(body) == {"ok": False, "exit": 2, "output": "refused: grant"}


def test_the_token_is_generated_once_and_no_setting_replaces_it(srv, monkeypatch):
    mod = srv["mod"]
    monkeypatch.setattr(mod.GR, "who", lambda: {"via": "terminal", "anonymous": False})
    t1 = mod.get_token()
    assert len(t1) >= 32 and mod.get_token() == t1 and mod.token_path().read_text(encoding="utf-8") == t1
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOARD_TOKEN", "a-chosen-token-123456")   # a session can set this
    assert mod.get_token() == t1
    assert mod.token_path().read_text(encoding="utf-8") == t1


def test_an_empty_token_is_refused(srv, monkeypatch):
    monkeypatch.setattr(srv["mod"], "get_token", lambda: "")
    with pytest.raises(ValueError):
        srv["mod"].make_server(0, lambda k, a: (0, ""))


def test_the_dispatch_command_serves_on_loopback(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    # Another test file imports a different module called `dispatch`: leave sys.modules and sys.path as found.
    monkeypatch.syspath_prepend(str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    before = sys.modules.pop("dispatch", None)
    import dispatch
    sys.modules.pop("dispatch", None)
    if before is not None:
        sys.modules["dispatch"] = before
    from interjector import boardserver

    seen = {}
    monkeypatch.setattr(boardserver, "serve", lambda port, run, announce=print: seen.update(port=port, run=run) or 0)
    assert dispatch.main(["board", "--serve", "--worker", "--port", "0"]) == 0
    assert seen["port"] == 0 and seen["run"] is dispatch.board_runner
    assert dispatch.main(["board", "--serve", "--port", "70000"]) == 2
    # Without --worker the command is the supervisor (interjector/boardsup.py), never the server itself.
    from interjector import boardsup
    monkeypatch.setattr(boardserver, "get_token", lambda: "t" * 24)
    ran = {}
    monkeypatch.setattr(boardsup, "supervise", lambda port, script, **k: ran.update(port=port) or 0)
    assert dispatch.main(["board", "--serve", "--port", "0"]) == 0
    assert ran == {"port": 0}


# ---- the cached owner queue (stale-while-revalidate) -------------------------------------------------
def _cache(ttl=60.0):
    from interjector import ownerq as Q
    state = {"calls": 0, "t": 0.0, "fail": False, "gate": threading.Event()}
    state["gate"].set()

    def fetcher(folders, with_work=False, repo_of=None):
        state["calls"] += 1
        state["gate"].wait(5)
        if state["fail"]:
            raise RuntimeError("boom")
        return {"owner": [{"ref": f"acme/x#{state['calls']}", "sessions": []}], "work": []}

    return Q.CachedQueue(ttl=ttl, fetcher=fetcher, clock=lambda: state["t"]), state


def test_queue_loads_empty_then_serves_the_copy(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    c, st = _cache()
    st["gate"].clear()
    first = c.get(["."])
    assert first["loading"] is True and first["owner"] == []
    st["gate"].set()
    c.wait()
    second = c.get(["."])
    assert second["loading"] is False and second["owner"][0]["ref"] == "acme/x#1" and st["calls"] == 1


def test_a_fresh_copy_is_not_refreshed(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    c, st = _cache()
    c.get(["."])
    c.wait()
    st["t"] = 59.0
    for _ in range(5):
        c.get(["."])
    c.wait()
    assert st["calls"] == 1


def test_a_stale_copy_is_served_at_once_and_refreshed_once(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    c, st = _cache()
    c.get(["."])
    c.wait()
    st["t"] = 61.0
    st["gate"].clear()
    outs = [c.get(["."]) for _ in range(5)]          # none waits on the slow refresh
    assert all(o["owner"][0]["ref"] == "acme/x#1" and not o["loading"] for o in outs)
    st["gate"].set()
    c.wait()
    assert st["calls"] == 2 and c.get(["."])["owner"][0]["ref"] == "acme/x#2"


def test_a_failed_refresh_keeps_the_last_copy_and_records_the_error(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    c, st = _cache()
    c.get(["."])
    c.wait()
    st["t"] = 100.0
    st["fail"] = True
    c.get(["."])
    c.wait()
    out = c.get(["."])
    assert out["owner"][0]["ref"] == "acme/x#1" and out["error"] == "RuntimeError" and not out["loading"]


def test_served_board_json_carries_loading_and_answers_fast(monkeypatch, tmp_path):
    import time
    from interjector import board as B
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GNOMONKIT_OWNER_QUEUE", raising=False)
    monkeypatch.setattr(B, "fetch_all", lambda: ([], None))
    c, st = _cache()
    st["gate"].clear()                                 # the lookup is slow: the request must not wait for it
    t0 = time.monotonic()
    board = B.collect(hosts=False, queue_cache=c)
    # the lookup waits up to 5 s on the gate, so the bound stays under that (not the shared 5x widening); the
    # loading flag and the empty queue below are what prove the request did not wait
    assert time.monotonic() - t0 < 4.5
    assert board["loading"] is True and board["owner_queue"] == [] and board["queue_error"] is None
    st["gate"].set()
    c.wait()
    assert B.collect(hosts=False, queue_cache=c)["owner_queue"][0]["ref"] == "acme/x#1"
    assert "loading" not in B.collect(hosts=False, queue=False)


def test_rotating_the_token_needs_the_current_token_and_replaces_it_everywhere(srv, monkeypatch):
    import gk_grants as GR
    mod, b = srv["mod"], srv["base"]
    mod.token_path().parent.mkdir(parents=True, exist_ok=True)
    mod.token_path().write_text(TOKEN, encoding="utf-8")
    assert call(b + "/api/rotate-token", "POST", {}, {"X-Board-Token": "nope"})[0] == 401
    assert mod.token_path().read_text(encoding="utf-8") == TOKEN
    code, body = call(b + "/api/rotate-token", "POST", {}, H)
    new = json.loads(body)["link"].split("token=")[1]
    assert code == 200 and len(new) >= 32 and new != TOKEN
    assert mod.token_path().read_text(encoding="utf-8") == new         # the file every reader reads
    assert GR.board_token() == new
    assert call(b + "/board.json", headers=H)[0] == 401                  # the old token is dead
    assert call(b + "/board.json", headers={"X-Board-Token": new})[0] == 200
    assert srv["calls"] == []                                            # no command ran
    text = Path(GR.audit_path()).read_text(encoding="utf-8")
    assert '"rotate-token"' in text and new not in text and TOKEN not in text


def _serve_announcements(mod, monkeypatch, owner):
    class Fake:
        token = "secret-token-value-123456"
        server_address = ("127.0.0.1", 4321)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(mod, "make_server", lambda port, run: Fake())
    monkeypatch.setattr(mod.GR, "is_owner", lambda *a, **k: owner)
    said = []
    mod.serve(0, lambda k, a: (0, ""), announce=said.append)
    return "\n".join(said)


def test_only_the_owner_is_shown_the_link_with_the_token(srv, monkeypatch):
    mod = srv["mod"]
    mine = _serve_announcements(mod, monkeypatch, owner=True)
    assert "?token=secret-token-value-123456" in mine
    theirs = _serve_announcements(mod, monkeypatch, owner=False)
    assert "secret-token-value-123456" not in theirs and "?token=" not in theirs
    assert "127.0.0.1:4321" in theirs and "still works" in theirs


def test_every_request_is_checked_against_the_token_file_so_another_servers_rotation_counts(srv):
    mod, b = srv["mod"], srv["base"]
    mod.token_path().parent.mkdir(parents=True, exist_ok=True)
    mod.token_path().write_text(TOKEN, encoding="utf-8")
    assert call(b + "/board.json", headers=H)[0] == 200
    other = "another-servers-new-token-0123456789abcdef"
    mod._write_token(mod.token_path(), other)               # what a second server's rotation does
    assert call(b + "/board.json", headers=H)[0] == 401     # this server never held `other`, and honours the file
    assert call(b + "/board.json", headers={"X-Board-Token": other})[0] == 200


def test_the_token_file_is_replaced_whole_never_truncated_in_place(srv, monkeypatch):
    mod = srv["mod"]
    p = mod.token_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("old-token", encoding="utf-8")
    seen = []
    real = os.replace

    def spy(a, b2):
        seen.append((Path(a).read_text(encoding="utf-8"), Path(a).parent == Path(b2).parent))
        return real(a, b2)

    monkeypatch.setattr(mod.os, "replace", spy)
    mod._write_token(p, "new-token")
    assert seen == [("new-token", True)]                    # written whole in the same folder, then one replace
    assert p.read_text(encoding="utf-8") == "new-token"
    assert [x.name for x in p.parent.iterdir() if x.name != p.name] == []


def test_the_page_has_a_two_press_rotate_control_that_follows_the_new_link():
    import interjector.board as BD
    html = BD.render(dict(BOARD, switches={"log": [], "unseen": 0}), live=TOKEN)
    assert 'id="rotform"' in html and "Rotate token" in html
    assert 'post("rotate-token"' in html and "location.replace(j.link)" in html
    assert 'rf.dataset.ask !== "1"' in html                 # the first press only asks


def test_a_missing_token_file_refuses_the_request_unless_the_server_was_built_with_its_own_token(srv):
    mod, b = srv["mod"], srv["base"]
    mod.token_path().parent.mkdir(parents=True, exist_ok=True)
    mod.token_path().write_text(TOKEN, encoding="utf-8")
    assert call(b + "/board.json", headers=H)[0] == 200
    new = "rotated-by-another-server-0123456789abcdef"
    mod._write_token(mod.token_path(), new)
    mod.token_path().unlink()                                   # the file is unreadable for a moment
    server = srv["s"]
    assert call(b + "/board.json", headers=H)[0] == 200         # built with its own token (the tests): may fall back
    if True:
        server.explicit = False
        assert call(b + "/board.json", headers=H)[0] == 401     # the board's own: never the held, maybe stale, token


def test_health_json_serves_the_health_check_behind_the_token(srv):
    from interjector import health as HL
    HL.save_state({"ran": 1000.0, "every_hours": 4, "orchestrator": {"session": "session_abc123", "name": "hub v1"},
                   "projects": {"demo": {"folder": "", "limits": {"budget": 150_000, "orchestrator_budget": 150_000,
                                                                  "compact_at": 170_000, "window": 200_000}}},
                   "findings": [{"id": "window-close|demo|primary", "kind": "window-close", "project": "demo",
                                 "text": "demo: too close", "item": "health:window-close|demo|primary",
                                 "recommended": {"setting": "autoCompactWindow", "value": 200_000}}],
                   "changes": []})
    assert call(srv["base"] + "/health.json")[0] == 401
    code, body = call(srv["base"] + "/health.json", headers=H)
    data = json.loads(body)
    assert code == 200 and data["schema"] == 1 and data["ok"] is False and data["ran_at"] == 1000.0
    assert data["limits"]["demo"]["handoff_budget_tokens"] == 150_000
    (rec,) = data["recommendations"]
    assert rec["from"] == 170_000 and rec["to"] == 200_000 and rec["setting"] == "autoCompactWindow"
    assert rec["answer"] == {"session": "session_abc123", "item": "health:window-close|demo|primary",
                             "approve": "approve", "decline": "decline"}
    # the answer goes through the existing answer action, to the orchestrator's queue, like any other
    code, _ = call(srv["base"] + "/api/answer", "POST", {"session": rec["answer"]["session"],
                                                         "item": rec["answer"]["item"], "answer": "approve"}, H)
    assert code == 200 and srv["calls"][-1][1][:2] == ["answers", "add"]


def test_rerun_runs_cores_queue_rerun_detached_and_is_audited(srv, monkeypatch):
    logged = []
    monkeypatch.setattr(srv["mod"].GR, "audit_append", lambda e: logged.append(e))
    b = srv["base"] + "/api/rerun"
    st, body = call(b, "POST", {"id": 12}, H)
    assert st == 200 and json.loads(body)["ok"] is True
    assert call(b, "POST", {"id": "13"}, H)[0] == 200        # the page posts the id as text
    assert srv["calls"] == [("core", ["queue", "rerun", "12", "--detach"]),
                            ("core", ["queue", "rerun", "13", "--detach"])]
    assert logged[0]["action"] == "rerun" and logged[0]["args"] == ["queue", "rerun", "12", "--detach"]
    assert TOKEN not in json.dumps(logged)


def test_rerun_refuses_anything_but_a_job_number(srv):
    b = srv["base"] + "/api/rerun"
    for body in ({}, {"id": "--force"}, {"id": "-3"}, {"id": 0}, {"id": True}, {"id": 1.5}, {"id": "12 13"},
                 {"id": [12]}, {"id": "1" * 12}):
        assert call(b, "POST", body, H)[0] == 400, body
    assert srv["calls"] == []


def test_a_refused_rerun_returns_cores_reason(srv):
    srv["s"].run = lambda kind, argv: (1, "job #12 cannot be run again: it was run again since, as #14")
    st, body = call(srv["base"] + "/api/rerun", "POST", {"id": 12}, H)
    assert st == 502 and "run again since" in json.loads(body)["output"]


def test_the_page_offers_run_again_only_where_the_stop_lets_it():
    from interjector import board as B
    rows = [{"id": 5, "label": "tests", "project": "proj", "outcome": "failed", "rerun": True, "why": ""},
            {"id": 6, "label": "build", "project": "proj", "outcome": "stopped", "rerun": False,
             "why": "stopped for plan usage; the stop still holds"}]
    page = B._reruns_block(rows)
    assert 'data-act="rerun" data-id="5"' in page and 'data-id="6"' not in page and "stop still holds" in page
    assert B._reruns_block([]) == ""
