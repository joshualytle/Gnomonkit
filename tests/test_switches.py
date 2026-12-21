"""The owner's switches on the board: grants, token access, CI-runner answers, the agent jobs' spend cap and the
guard switches, each changed through the board server (core's command with --from-board and the board's token in
GNOMONKIT_BOARD_ACTION), logged in the switch log and undone from it; the orchestrator's grant orders; and the
guard keeping agents off all of it.

Synthetic data only: a made-up home, Gnomonkit folder, Claude config folder and project folders under pytest's
tmp_path, a made-up process table and session list, and a made-up board token. No real board, token or session.
"""
import io
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (str(CORE), str(CORE / "hooks"), str(ROOT / "plugins" / "interjector")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_blocks as BK  # noqa: E402
import gk_grants as G  # noqa: E402
import gk_tokens as TK  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import agentjobs as AJ  # noqa: E402
from gnomonkit_cmds import ci as CI  # noqa: E402
from gnomonkit_cmds import grants as GC  # noqa: E402
from gnomonkit_cmds import switches as SW  # noqa: E402
from gnomonkit_cmds import tokens as TC  # noqa: E402

WORD = "confirm-0042"
pytestmark = pytest.mark.real_caller
SCRUB = ("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CONFIG_DIR")
# The board's token, built at runtime: a made-up value, never a real one.
BOARD_TOKEN = "board-" + "token-" + "q" * 16
HTTP_TOKEN = BOARD_TOKEN       # the server checks the token file, which seed_token() fills with this
CLAUDE_PROC, SHELL_PROC = 990101, 990102
RUN = {"sid": None, "claude": False}
HUB_ID, SUB_ID = "sess-hub-0101", "sess-sub-0101"
ORDER = "let the hub start sessions in the alpha project"
VAR = "EXAMPLE_" + "API_" + "KEY"


def _table():
    return [{"pid": os.getpid(), "ppid": SHELL_PROC, "name": "python.exe", "created": 300, "exe": "x"},
            {"pid": SHELL_PROC, "ppid": CLAUDE_PROC, "name": "bash.exe", "created": 200, "exe": "x"},
            {"pid": CLAUDE_PROC, "ppid": 1, "name": "claude.exe" if RUN["claude"] else "explorer.exe",
             "created": 100, "exe": "x"}]


def _listed(*_a):
    return [{"sessionId": RUN["sid"], "id": RUN["sid"], "pid": CLAUDE_PROC}] if RUN["sid"] else []


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(SCRUB) or k in SESSION_VARS:
            monkeypatch.delenv(k, raising=False)
    RUN.update(sid=None, claude=False)
    monkeypatch.setattr(G, "process_table", _table)
    monkeypatch.setattr(G, "runtime_sessions", _listed)
    monkeypatch.setattr(G, "_system_exe", lambda exe, windows=None: bool(exe))   # the location rule: its own tests
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    gk = h / ".gnomonkit"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(h / "personal.toml"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setattr(GC, "confirm_word", lambda kind="grant": WORD)
    monkeypatch.setattr(TC, "confirm_word", lambda kind="allow": WORD)
    fake = tmp_path / "fake_claude.py"
    fake.write_text("print('[]')\n", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", json.dumps([sys.executable, str(fake)]))
    return gk


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    for name in ("alpha", "beta", "hub"):
        (root / name).mkdir(parents=True)
    return root


class Term(io.StringIO):
    def isatty(self):
        return True


def at_terminal(monkeypatch, answers=""):
    monkeypatch.setattr(C, "_is_console", lambda stream: True)
    monkeypatch.setattr(G, "_console", lambda stream: bool(stream and stream.isatty()))   # the one caller check
    monkeypatch.setattr(sys, "stdin", Term(answers))
    monkeypatch.setattr(sys, "stdout", Term())


def seed_token():
    """The board server's own token file, as the server leaves it: the only place the token is read from."""
    p = os.path.join(G.gnomonkit_home(), "interjector", "board_token")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8").write(BOARD_TOKEN)


def phone(monkeypatch):
    """The owner's phone: the board server runs core with its token in GNOMONKIT_BOARD_ACTION."""
    seed_token()
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", BOARD_TOKEN)


def cli(*argv):
    """One command as its own process: who it is is decided afresh, from the environment the test set (the entry
    point removes the proof from it, so it is put back for the next command)."""
    held = {n: os.environ[n] for n in G.PROOF_NAMES if n in os.environ}
    G.forget_caller()
    try:
        return gnomonkit.main(list(argv))
    finally:
        os.environ.update(held)
        G.forget_caller()


def log():
    return SW.rows()


def changes():
    return [r for r in log() if r.get("event") == "switch-change"]


# ---- the board server, end to end --------------------------------------------------------------------
@pytest.fixture
def board(monkeypatch):
    """A real board server on 127.0.0.1 whose runner runs core's command in this process, as the owner's phone
    does: with the board's token in GNOMONKIT_BOARD_ACTION."""
    from interjector import boardserver as BS
    seed_token()
    calls = []

    def run(kind, argv):
        calls.append((kind, list(argv)))
        assert kind == "core"
        return gnomonkit.main(list(argv)), ""

    s = BS.make_server(0, run, token=HTTP_TOKEN, collect=lambda: {"generated": 0, "counts": {}, "sessions": []})
    threading.Thread(target=s.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % s.server_address[1]

    def post(action, body, token=HTTP_TOKEN):
        req = urllib.request.Request(base + "/api/" + action, method="POST", data=json.dumps(body).encode(),
                                     headers={"X-Board-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode() or "{}")

    yield {"post": post, "calls": calls}
    s.shutdown()
    s.server_close()


def test_grants_add_remove_and_undo_through_the_board(board, monkeypatch, work):
    phone(monkeypatch)
    alpha = str(work / "alpha")
    code, j = board["post"]("grants", {"op": "add", "from": alpha, "to": ["same-project"], "actions": ["spawn"]})
    assert code == 200 and j["ok"], j
    loaded = G.load()
    assert loaded.ok and [g.source["actions"] for g in loaded.grants] == [["spawn"]]
    row = changes()[-1]
    assert row["kind"] == "grants-add" and row["via"] == "board" and row["loosened"] is True
    assert row["undo"]["grant"] == loaded.grants[0].source
    gid = GC.grant_id(loaded.grants[0].source)
    # A stale id (the list moved since the page was drawn) changes nothing.
    code, j = board["post"]("grants", {"op": "remove", "number": 1, "expect": "0" * 12})
    assert code == 502 and len(G.load().grants) == 1
    code, j = board["post"]("grants", {"op": "remove", "number": 1, "expect": gid})
    assert code == 200 and G.load().grants == []
    removed = changes()[-1]
    assert removed["kind"] == "grants-remove"
    code, j = board["post"]("switch-undo", {"id": removed["id"]})
    assert code == 200 and len(G.load().grants) == 1
    code, j = board["post"]("switch-undo", {"id": removed["id"]})            # once only
    assert code == 502
    code, j = board["post"]("switch-undo", {"id": row["id"]})                  # undo the add: gone again
    assert code == 200 and G.load().grants == []
    assert [c[1][:2] for c in board["calls"]] == [["grants", "add"], ["grants", "remove"], ["grants", "remove"],
                                                 ["switches", "undo"], ["switches", "undo"], ["switches", "undo"]]
    assert BOARD_TOKEN not in Path(SW.log_path()).read_text(encoding="utf-8")


def test_token_access_through_the_board_with_undo(board, monkeypatch, work):
    phone(monkeypatch)
    alpha = str(work / "alpha")
    assert board["post"]("tokens", {"op": "allow", "var": VAR, "projects": [alpha]})[0] == 200
    t = TK.load()
    assert [(e.variable, [x.raw for x in e.projects]) for e in t.entries] == [(VAR, [G.resolve(alpha)])]
    allow = changes()[-1]
    assert board["post"]("tokens", {"op": "revoke", "number": 1, "expect": "OTHER_VAR"})[0] == 502
    assert board["post"]("tokens", {"op": "revoke", "number": 1, "expect": VAR})[0] == 200
    assert TK.load().entries == []
    revoke = changes()[-1]
    assert board["post"]("switch-undo", {"id": revoke["id"]})[0] == 200
    assert [e.variable for e in TK.load().entries] == [VAR]
    assert board["post"]("switch-undo", {"id": allow["id"]})[0] == 200
    assert TK.load().entries == []
    assert board["post"]("tokens", {"op": "session-vars", "action": "add", "name": VAR})[0] == 200
    assert TK.load().session_vars == [VAR]
    sv = changes()[-1]
    assert board["post"]("tokens", {"op": "op-var", "name": "OP_" + "SERVICE_TOKEN"})[0] == 200
    assert TK.load().op_var == "OP_SERVICE_TOKEN"
    op = changes()[-1]
    assert board["post"]("switch-undo", {"id": sv["id"]})[0] == 200 and TK.load().session_vars == []
    assert board["post"]("switch-undo", {"id": op["id"]})[0] == 200 and TK.load().op_var is None
    kinds = [r["kind"] for r in changes()]
    assert kinds == ["tokens-allow", "tokens-revoke", "tokens-session-vars", "tokens-op-var"]


def test_an_undo_refuses_when_a_later_change_replaced_it(board, monkeypatch):
    phone(monkeypatch)
    assert board["post"]("tokens", {"op": "op-var", "name": "FIRST_VAR"})[0] == 200
    first = changes()[-1]
    assert board["post"]("tokens", {"op": "op-var", "name": "SECOND_VAR"})[0] == 200
    code, j = board["post"]("switch-undo", {"id": first["id"]})
    assert code == 502 and TK.load().op_var == "SECOND_VAR"
    # The refused undo is marked failed, so it is not shown as made.
    assert SW.view()["changes"][0]["kind"] == "tokens-op-var" and not SW.view()["changes"][0]["undo"]


def test_ci_answers_through_the_board_with_undo(board, monkeypatch, work):
    phone(monkeypatch)
    beta = str(work / "beta")
    assert board["post"]("ci", {"op": "allow", "folder": beta})[0] == 200
    key = CI._key(CI.project_of(beta))
    assert CI.answers()[key]["state"] == "allowed"
    allow = changes()[-1]
    assert allow["kind"] == "ci-answer" and allow["loosened"] is True and allow["undo"]["old"] is None
    assert board["post"]("ci", {"op": "deny", "folder": beta})[0] == 200
    deny = changes()[-1]
    assert board["post"]("switch-undo", {"id": allow["id"]})[0] == 502          # the deny came after
    assert board["post"]("switch-undo", {"id": deny["id"]})[0] == 200
    assert CI.answers()[key]["state"] == "allowed"
    assert board["post"]("switch-undo", {"id": allow["id"]})[0] == 200
    assert key not in CI.answers()


def test_the_agent_jobs_cap_through_the_board_with_undo(board, monkeypatch):
    phone(monkeypatch)
    assert board["post"]("agent-jobs-cap", {"amount": 25})[0] == 200
    assert AJ.read_cap() == 25
    first = changes()[-1]
    assert board["post"]("agent-jobs-cap", {"amount": 40})[0] == 200
    second = changes()[-1]
    assert second["loosened"] is True and second["undo"] == {"old": 25, "new": 40}
    assert board["post"]("switch-undo", {"id": first["id"]})[0] == 502
    assert board["post"]("switch-undo", {"id": second["id"]})[0] == 200 and AJ.read_cap() == 25
    assert board["post"]("switch-undo", {"id": first["id"]})[0] == 200
    assert AJ.read_cap() is None and not os.path.exists(AJ.cap_path())


def test_a_guard_switch_through_the_board_with_undo(board, monkeypatch):
    phone(monkeypatch)
    assert BK.level("heredoc") == "keep"
    assert board["post"]("blocks", {"id": "heredoc", "level": "warn"})[0] == 200
    assert BK.level("heredoc") == "warn"
    row = changes()[-1]
    assert row["kind"] == "blocks-set" and row["loosened"] is True
    assert board["post"]("blocks", {"id": "protected_files", "level": "off"})[0] == 502   # no switch
    assert board["post"]("blocks", {"id": "reply_check", "level": "warn"})[0] == 502      # not one of its levels
    assert board["post"]("switch-undo", {"id": row["id"]})[0] == 200
    assert BK.level("heredoc") == "keep"


def test_every_switch_refuses_a_post_without_the_boards_token(board, monkeypatch, work):
    phone(monkeypatch)
    forms = [("grants", {"op": "add", "from": str(work / "alpha"), "to": ["same-project"], "actions": ["spawn"]}),
             ("tokens", {"op": "allow", "var": VAR, "projects": ["*"]}),
             ("ci", {"op": "allow", "folder": str(work / "beta")}),
             ("agent-jobs-cap", {"amount": 10}), ("blocks", {"id": "heredoc", "level": "off"}),
             ("trust-sync", {}), ("switch-undo", {"id": "a" * 12})]
    for action, body in forms:
        assert board["post"](action, body, token="wrong-" + "x" * 18)[0] == 401
    assert board["calls"] == [] and log() == []


@pytest.mark.parametrize("argv", [
    ["grants", "add", "--from", "/x/alpha", "--to", "same-project", "--actions", "spawn", "--from-board"],
    ["grants", "remove", "1", "--from-board"],
    ["tokens", "allow", "--var", VAR, "--project", "*", "--from-board"],
    ["tokens", "op-var", "SOME_VAR", "--from-board"],
    ["ci", "allow", "/x/beta", "--from-board"],
    ["agent-jobs", "cap", "10", "--from-board"],
    ["blocks", "set", "heredoc", "off", "--from-board"],
    ["trust", "sync", "--from-board"],
    ["switches", "undo", "a" * 12, "--from-board"],
    ["switches", "seen", "all", "--from-board"],
])
def test_the_board_flag_without_the_token_or_with_a_wrong_one_changes_nothing(argv, monkeypatch, capsys):
    seed_token()
    assert cli(*argv) == 2
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "wrong-" + "token-" + "v" * 12)
    assert cli(*argv) == 2
    err = capsys.readouterr().err
    assert "board server's token" in err and "terminal" not in err
    assert log() == [] and not os.path.exists(G.grants_path()) and not os.path.exists(AJ.cap_path())


@pytest.mark.parametrize("argv", [
    ["blocks", "set", "heredoc", "off"], ["switches", "undo", "a" * 12], ["switches", "seen", "all"],
    ["usage", "orders", "off"],
])
def test_an_agents_shell_gets_the_board_route(argv, capsys):
    assert cli(*argv) == 2
    err = capsys.readouterr().err
    assert "on the board" in err and "terminal" not in err
    assert log() == []


def test_the_terminal_route_asks_for_the_word_and_logs_it(monkeypatch):
    at_terminal(monkeypatch, "confirm\n")
    assert cli("blocks", "set", "heredoc", "off") == 0
    assert BK.level("heredoc") == "off" and changes()[-1]["via"] == "terminal"
    at_terminal(monkeypatch, "no\n")
    assert cli("agent-jobs", "cap", "10") == 2 and AJ.read_cap() is None
    at_terminal(monkeypatch, "confirm\n")
    assert cli("switches", "undo", changes()[-1]["id"]) == 0 and BK.level("heredoc") == "keep"


def test_usage_orders_has_a_terminal_route(home, monkeypatch, work):
    import gk_usage as U
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "orders", "off") == 0
    assert U.orders()["on"] is False
    at_terminal(monkeypatch, "wrong\n")
    assert cli("usage", "orders", "on") == 2 and U.orders()["on"] is False
    rows = [json.loads(x) for x in Path(G.audit_path("usage")).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["event"] == "usage-orders" and rows[-1]["via"] == "terminal"


# ---- forged or damaged log rows --------------------------------------------------------------------------
def _forge(kind, undo):
    rid = "f" * 12
    assert G.audit_append({"event": "switch-change", "id": rid, "kind": kind, "via": "board", "what": "x",
                           "undo": undo}, SW.log_path())
    return rid


@pytest.mark.parametrize("kind, undo", [
    ("tokens-revoke", {"entry": {"variable": VAR, "projects": ["relative/folder"]}}),
    ("tokens-revoke", {"entry": {"variable": "bad name", "projects": ["*"]}}),
    ("grants-remove", {"grant": {"from": "*", "to": ["*"], "actions": ["all"], "agents": ["claude"], "x": 1}}),
    ("tokens-op-var", {"old": "a;b", "new": None}),
    ("blocks-set", {"id": "heredoc", "key": "blocks.interlock", "old": None, "new": "off"}),
    ("agent-jobs-cap", {"old": 5000, "new": None}),
    ("ci-answer", {"folder": "/x", "old": {"folder": "/y", "state": "allowed"}, "new": "denied"}),
    ("not-a-kind", {"anything": 1}),
])
def test_a_forged_row_is_never_undone(kind, undo, monkeypatch):
    phone(monkeypatch)
    rid = _forge(kind, undo)
    assert cli("switches", "undo", rid, "--from-board") == 2
    assert not os.path.exists(G.grants_path()) and not os.path.exists(TK.tokens_path())
    assert not os.path.exists(AJ.cap_path())


# ---- the orchestrator's grant orders -------------------------------------------------------------------
def fleet(home, work, monkeypatch):
    d = home / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "roles.json").write_text(json.dumps({
        HUB_ID: {"role": "primary", "project": str(work / "hub"), "name": "hub:main", "sessionId": HUB_ID,
                 "started": "2026-01-01T00:00:00Z"},
        SUB_ID: {"role": "sub", "project": str(work / "hub"), "name": "sub:hub/task", "sessionId": SUB_ID,
                 "parent_id": HUB_ID, "started": "2026-01-01T00:00:00Z"}}), encoding="utf-8")
    phone(monkeypatch)
    assert cli("usage", "orders", "on", str(work / "hub"), "--from-board") == 0



def owners_file(monkeypatch, work, named=True):
    """A projects root, and a grants file the owner wrote on the board: one grant inside beta only and, when
    `named`, one that names the hub as the orchestrator project (it may start and message sessions in beta)."""
    monkeypatch.setenv("GNOMONKIT_PROJECTS_ROOT", str(work))
    phone(monkeypatch)
    assert cli("grants", "add", "--from", str(work / "beta"), "--to", "same-project", "--actions", "spawn",
               "--from-board") == 0
    if named:
        assert cli("grants", "add", "--from", str(work / "hub"), "--to", str(work / "beta"), "--actions",
                   "spawn,message", "--from-board") == 0


def as_session(monkeypatch, sid):
    RUN.update(sid=sid, claude=True)
    monkeypatch.delenv("GNOMONKIT_BOARD_ACTION", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)


def test_the_orchestrator_changes_a_grant_on_the_owners_order_and_the_board_flags_it(home, monkeypatch, work):
    from interjector import board as B
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    phone(monkeypatch)
    assert cli("usage", "orders", "off", "--from-board") == 0          # the limits switch does not gate grants
    as_session(monkeypatch, HUB_ID)
    alpha = str(work / "alpha")
    assert cli("grants", "add", "--from", str(work / "hub"), "--to", alpha, "--actions", "spawn") == 2   # no order
    assert cli("grants", "add", "--from", str(work / "hub"), "--to", alpha, "--actions", "spawn",
               "--order", ORDER) == 0
    row = changes()[-1]
    assert row["via"] == "order" and row["session"] == HUB_ID and row["order"] == ORDER
    v = B.switches_view()
    assert v["unseen"] == 1 and v["log"][0]["unseen"] and v["log"][0]["undoable"]
    page = B._switches_block(v)
    assert "changed by the orchestrator" in page and "switch-seen" in page and "switch-undo" in page
    assert cli("switches", "seen", row["id"]) == 2                     # Seen is the owner's
    assert cli("switches", "undo", row["id"]) == 2                     # so is Undo
    phone(monkeypatch)
    assert cli("switches", "seen", row["id"], "--from-board") == 0
    assert B.switches_view()["unseen"] == 0


def test_a_sub_or_another_session_cannot_order_a_grant(home, monkeypatch, work, capsys):
    fleet(home, work, monkeypatch)
    as_session(monkeypatch, SUB_ID)
    assert cli("grants", "add", "--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn",
               "--order", ORDER) == 2
    err = capsys.readouterr().err
    assert "orchestrator" in err and "terminal" not in err
    as_session(monkeypatch, "sess-unknown-01")
    assert cli("grants", "remove", "1", "--order", ORDER) == 2
    assert not os.path.exists(G.grants_path()) and log() == []


# ---- the guard -------------------------------------------------------------------------------------------
def guard(command, session=None, agent=None):
    import grants_guard as GG
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": os.getcwd()}
    if session:
        payload["session_id"] = session
    if agent:
        payload["agent_id"] = agent
    return GG.check(payload)


@pytest.mark.parametrize("command, kind", [
    ("python gnomonkit.py blocks set heredoc off", "blocks"),
    ("python gnomonkit.py blocks setup", "blocks"),
    ("python gnomonkit.py switches undo abcdefabcdef", "switches"),
    ("python gnomonkit.py switches seen all --from-board", "switches"),
    ("python gnomonkit.py agent-jobs cap 900", "usage"),
    ("python gnomonkit.py trust sync --from-board", "trust"),
    ("python gnomonkit.py ci allow /x --from-board", "ci"),
    ("python gnomonkit.py tokens allow --var X --project '*'", "tokens"),
    ("cat ~/.gnomonkit/switches/audit.jsonl", "switches"),
])
def test_the_guard_keeps_agents_off_the_switches(command, kind):
    assert guard(command) == kind


def test_reading_the_switches_is_free():
    for c in ("python gnomonkit.py switches", "python gnomonkit.py switches list --json",
              "python gnomonkit.py blocks list"):
        assert guard(c) is None, c


def test_the_switch_log_is_a_protected_file(home):
    import grants_guard as GG
    p = str(home / "switches" / "audit.jsonl")
    assert GG.check({"tool_name": "Write", "tool_input": {"file_path": p, "content": "{}"}}) == "switches"
    assert GG.check({"tool_name": "Edit", "tool_input": {"file_path": p + ".tmp"}}) == "switches"
    assert "switches/audit.jsonl" in GG.message("switches") and "terminal" not in GG.message("switches")


def test_the_guard_lets_the_orchestrator_order_a_grant_and_no_one_else(home, monkeypatch, work):
    fleet(home, work, monkeypatch)
    cmd = 'python gnomonkit.py grants add --from /x --to /y --actions spawn --order "%s"' % ORDER
    assert guard(cmd, session=HUB_ID) is None
    assert guard(cmd, session=SUB_ID) == "grants"
    assert guard(cmd, session=HUB_ID, agent="a" + "0" * 16) == "grants"              # a subagent in the hub
    assert guard(cmd.replace("--order", "--from-board --order"), session=HUB_ID) == "grants"
    assert guard("python gnomonkit.py grants add --from /x --to /y --actions spawn", session=HUB_ID) == "grants"
    assert guard("python gnomonkit.py switches undo abcdefabcdef", session=HUB_ID) == "switches"
    assert guard('python gnomonkit.py grants remove 1 --order "%s"' % ORDER, session=HUB_ID) == "grants"


def test_no_switch_refusal_sends_anyone_to_a_terminal():
    import grants_guard as GG
    for kind in ("grants", "tokens", "ci", "switches", "blocks", "usage", "trust"):
        assert "terminal" not in GG.message(kind).lower(), kind
    assert "Switches: grants" in GG.message("grants") and "--order" in GG.message("grants")


# ---- the board's build() and page -------------------------------------------------------------------------
def test_each_switch_form_becomes_one_core_command():
    from interjector import boardserver as BS
    seed_token()
    cases = [
        (("grants", {"op": "add", "from": "/w/hub", "to": ["/w/a", "/w/b"], "except": ["/w/a/x"],
                     "actions": ["spawn", "message"], "agents": ["claude"]}),
         ["grants", "add", "--from", "/w/hub", "--to", "/w/a", "--to", "/w/b", "--except", "/w/a/x",
          "--actions", "spawn,message", "--agents", "claude", "--from-board"]),
        (("grants", {"op": "remove", "number": 2, "expect": "0123456789ab"}),
         ["grants", "remove", "2", "--expect", "0123456789ab", "--from-board"]),
        (("trust-sync", {}), ["trust", "sync", "--from-board"]),
        (("tokens", {"op": "allow", "var": VAR, "projects": "*"}),
         ["tokens", "allow", "--var", VAR, "--project", "*", "--from-board"]),
        (("tokens", {"op": "revoke", "number": 1, "expect": VAR}),
         ["tokens", "revoke", "1", "--expect", VAR, "--from-board"]),
        (("tokens", {"op": "session-vars", "action": "remove", "name": VAR}),
         ["tokens", "session-vars", "remove", VAR, "--from-board"]),
        (("tokens", {"op": "op-var", "name": "none"}), ["tokens", "op-var", "none", "--from-board"]),
        (("ci", {"op": "deny", "folder": "/w/a"}), ["ci", "deny", "/w/a", "--from-board"]),
        (("agent-jobs-cap", {"amount": 12}), ["agent-jobs", "cap", "12", "--from-board"]),
        (("blocks", {"id": "heredoc", "level": "warn"}), ["blocks", "set", "heredoc", "warn", "--from-board"]),
        (("switch-undo", {"id": "0123456789ab"}), ["switches", "undo", "0123456789ab", "--from-board"]),
        (("switch-seen", {"id": "all"}), ["switches", "seen", "all", "--from-board"]),
    ]
    for (action, body), argv in cases:
        assert BS.build(action, body) == ("core", argv), action


@pytest.mark.parametrize("action, body", [
    ("grants", {"op": "add", "from": "--x", "to": ["/y"], "actions": ["spawn"]}),
    ("grants", {"op": "add", "from": "/x", "to": ["-y"], "actions": ["spawn"]}),
    ("grants", {"op": "add", "from": "/x", "to": ["/y"], "actions": ["--all"]}),
    ("grants", {"op": "add", "from": "/x", "to": [], "actions": ["spawn"]}),
    ("grants", {"op": "remove", "number": True, "expect": "0123456789ab"}),
    ("grants", {"op": "remove", "number": 1}),
    ("grants", {"op": "wipe"}),
    ("tokens", {"op": "allow", "var": "A B", "projects": ["*"]}),
    ("tokens", {"op": "allow", "var": VAR, "projects": ["*"] * 21}),
    ("tokens", {"op": "session-vars", "action": "clear", "name": VAR}),
    ("ci", {"op": "allow", "folder": "-rf"}),
    ("agent-jobs-cap", {"amount": 5000}),
    ("agent-jobs-cap", {"amount": "10"}),
    ("agent-jobs-cap", {"amount": 12.5}),            # whole dollars only
    ("agent-jobs-cap", {"amount": 40.0}),
    ("blocks", {"id": "heredoc", "level": "disabled"}),
    ("blocks", {"id": "--help", "level": "off"}),
    ("switch-undo", {"id": "all"}),
    ("switch-seen", {"id": "--from-board"}),
])
def test_bad_switch_input_is_refused_before_anything_runs(action, body):
    from interjector import boardserver as BS
    seed_token()
    with pytest.raises(BS.BadRequest):
        BS.build(action, body)


def test_the_board_shows_the_switches_with_their_forms(home, monkeypatch, work):
    from interjector import board as B
    phone(monkeypatch)
    assert cli("agent-jobs", "cap", "15", "--from-board") == 0
    assert cli("tokens", "allow", "--var", VAR, "--project", str(work / "alpha"), "--from-board") == 0
    v = B.switches_view()
    assert v["cap"] == 15 and v["tokens"][0]["variable"] == VAR
    assert {b["id"] for b in v["blocks"]} >= {"heredoc", "interlock"}
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "switches": v}, live="tok")
    for needle in ('data-act="grants"', 'data-act="tokens"', 'data-act="ci"', 'data-act="agent-jobs-cap"',
                   'data-act="blocks"', 'data-sw="trust-sync"', 'data-sw="switch-undo"', "Press again to confirm"):
        assert needle in page, needle
    assert "Switches" not in B.render({"generated": 0, "counts": {}, "sessions": [], "switches": v})


def test_the_board_adds_and_shows_a_grant_for_the_assistant(home, monkeypatch, work):
    """The board's grant form has an agents field, and a grant that is not for `claude` says whose it is, so
    an assistant's grant is never mistaken for one the sessions can use."""
    from interjector import board as B
    from interjector import boardserver as BS
    seed_token()
    body = {"op": "add", "from": str(work / "hub"), "to": [str(work / "alpha")], "actions": ["message"],
            "agents": ["assistant"]}
    kind, argv = BS.build("grants", body)
    phone(monkeypatch)
    assert cli(*argv) == 0
    assert cli("grants", "add", "--from", str(work / "hub"), "--to", str(work / "beta"), "--actions", "spawn",
               "--from-board") == 0
    v = B.switches_view()
    assert [g["agents"] for g in v["grants"]] == [["assistant"], ["claude"]]
    page = B._switches_block(v)
    assert "may message (agents: assistant)" in page and "may spawn (agents" not in page
    assert '<input name="agents"' in page


# ---- the review's points: a console is not the owner, the order bounds, the log, the guard ---------------------
def test_a_session_with_a_console_is_not_the_owner_at_a_terminal(monkeypatch, capsys):
    """A process with a Claude ancestor is an agent even when it holds a console (a pseudo-terminal) and types
    the word: every switch this change converts is refused."""
    RUN.update(claude=True)
    rid = _forge("blocks-set", {"id": "heredoc", "key": "blocks.heredoc", "old": None, "new": "off"})
    for argv in (["blocks", "set", "heredoc", "off"], ["switches", "seen", "all"], ["switches", "undo", rid],
                 ["agent-jobs", "cap", "10"], ["usage", "orders", "off"],
                 ["grants", "add", "--from", "/x", "--to", "same-project", "--actions", "spawn"]):
        at_terminal(monkeypatch, "confirm\n" + WORD + "\n")
        assert cli(*argv) == 2, argv
    assert BK.level("heredoc") == "keep" and AJ.read_cap() is None and not os.path.exists(G.grants_path())
    assert [r["event"] for r in log()] == ["switch-change"]


def test_seen_at_a_terminal_asks_for_the_word(monkeypatch):
    rid = "e" * 12
    assert G.audit_append({"event": "switch-change", "id": rid, "kind": "grants-add", "via": "order",
                           "what": "x", "session": HUB_ID, "order": ORDER}, SW.log_path())
    at_terminal(monkeypatch, "no\n")
    assert cli("switches", "seen", rid) == 2
    assert [r for r in log() if r.get("event") == "switch-seen"] == []
    at_terminal(monkeypatch, "confirm\n")
    assert cli("switches", "seen", rid) == 0
    assert [r["of"] for r in log() if r.get("event") == "switch-seen"] == [[rid]]


def test_the_owner_at_a_terminal_may_pass_an_order(monkeypatch, work):
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("grants", "add", "--from", str(work / "beta"), "--to", "same-project", "--actions", "spawn",
               "--order", "my own words") == 0
    row = changes()[-1]
    assert row["via"] == "terminal" and row["order"] == "my own words"


def _hub_order(*extra):
    return cli("grants", "add", *extra, "--order", ORDER)


@pytest.mark.parametrize("bad, why", [
    (lambda w, t: ["--from", str(w / "alpha"), "--to", str(w / "beta"), "--actions", "spawn"],   # not its own
     "`--from` must be exactly"),
    (lambda w, t: ["--from", str(w / "hub") + "/**", "--to", str(w / "beta"), "--actions", "spawn"],
     "`--from` must be exactly"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", "*", "--actions", "spawn"], "not a pattern"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", "same-project", "--actions", "spawn"], "not a pattern"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w) + "/**", "--actions", "spawn"], "not a pattern"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "alpha") + "/*", "--actions", "spawn"],
     "not a pattern"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w), "--actions", "spawn"],               # the parent
     "not a folder directly inside"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "hub"), "--actions", "spawn"],       # itself
     "the orchestrator's own folder"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "gamma"), "--actions", "spawn"],     # no such folder
     "is not an existing folder"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(t), "--actions", "spawn"],               # elsewhere
     "not a folder directly inside"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "alpha"), "--to", str(w / "beta"), "--actions",
                   "spawn"], "exactly one project folder"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w) + "/**", "--except", str(w / "beta"),
                   "--actions", "spawn"], "not a pattern"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "alpha"), "--actions", "spawn", "--except",
                   str(w / "alpha" / "x")], "takes no `--except`"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "alpha"), "--actions", "spawn", "--agents", "helper"],
     "default agent only"),
    (lambda w, t: ["--from", str(w / "hub"), "--to", str(w / "alpha"), "--actions", "spawn",
                   "--agents", "claude,helper"], "default agent only"),
])
def test_a_grant_order_stays_inside_its_bounds(bad, why, home, monkeypatch, work, tmp_path, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    before = G.load().data
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order(*bad(work, outside)) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert why in err, err
    assert "Switches: grants" in err and "terminal" not in err
    assert G.load().data == before and [r["kind"] for r in changes()] == ["grants-add", "grants-add"]


def test_an_order_never_removes_a_grant(home, monkeypatch, work, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    gid = GC.grant_id(G.load().grants[0].source)
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert cli("grants", "remove", "1", "--expect", gid, "--order", ORDER) == 2
    assert "Switches: grants" in capsys.readouterr().err and len(G.load().grants) == 2


def test_an_order_never_writes_the_first_grants_file(home, monkeypatch, work, capsys):
    """With no file the default grant covers the projects root; the first file replaces it, which only the
    owner decides."""
    fleet(home, work, monkeypatch)
    monkeypatch.setenv("GNOMONKIT_PROJECTS_ROOT", str(work))
    as_session(monkeypatch, HUB_ID)
    assert _hub_order("--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn") == 2
    assert "Switches: grants" in capsys.readouterr().err and not os.path.exists(G.grants_path())


def test_an_order_never_changes_which_project_is_the_orchestrator(home, monkeypatch, work, capsys):
    """The order's bound is read from the grants file, so with no orchestrator project named there (the owner
    has made none a candidate) there is no order at all; once the owner has, an order keeps the set as it is."""
    import gk_usage as U
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work, named=False)
    hub, alpha, beta = (str(work / n) for n in ("hub", "alpha", "beta"))
    as_session(monkeypatch, HUB_ID)
    n = len(G.load().grants)
    capsys.readouterr()
    for extra in (["--to", alpha, "--actions", "spawn,handoff,stop"], ["--to", alpha, "--actions", "message"],
                  ["--to", beta, "--actions", "all"]):
        assert _hub_order("--from", hub, *extra) == 2, extra
        err = capsys.readouterr().err
        assert "names no orchestrator project" in err and "Switches: grants" in err
    assert len(G.load().grants) == n
    phone(monkeypatch)
    assert cli("grants", "add", "--from", hub, "--to", beta, "--actions", "spawn,message", "--from-board") == 0
    cands = G.grant_candidates()
    assert cands == [G.resolve(hub)]
    as_session(monkeypatch, HUB_ID)
    for extra in (["--to", alpha, "--actions", "all"], ["--to", beta, "--actions", "stop"]):
        proj = U.orchestrator_project()
        assert _hub_order("--from", hub, *extra) == 0, extra
        assert G.grant_candidates() == cands and U.orchestrator_project() == proj


def test_a_change_whose_undo_would_not_fit_the_log_is_not_made(monkeypatch):
    made = []
    big = {"grant": {"from": "/" + "x" * (G.FIELD_MAX + 5), "to": ["same-project"], "actions": ["spawn"]}}
    with pytest.raises(C.CommandError, match="Undo"):
        SW.change("grants-add", {"via": "board"}, "add a long grant", big, lambda: made.append(1))
    assert made == [] and log() == []
    many = {"grant": {"from": "/x", "to": ["/y%d" % i for i in range(60)], "actions": ["spawn"]}}
    with pytest.raises(C.CommandError):
        SW.change("grants-add", {"via": "board"}, "add a wide grant", many, lambda: made.append(1))
    assert made == [] and log() == []
    SW.change("grants-add", {"via": "board"}, "add a grant", {"grant": {"from": "/x"}}, lambda: made.append(1))
    assert made == [1] and changes()[-1]["undo"] == {"grant": {"from": "/x"}}


def test_the_order_text_fits_what_the_log_keeps(home, monkeypatch, work):
    assert SW.ORDER_MAX <= G.FIELD_MAX
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    as_session(monkeypatch, HUB_ID)
    long = "x" * (SW.ORDER_MAX + 1)
    assert cli("grants", "add", "--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn",
               "--order", long) == 2
    assert cli("grants", "add", "--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn",
               "--order", long[:SW.ORDER_MAX]) == 0
    assert changes()[-1]["order"] == long[:SW.ORDER_MAX]


PROOF_ENV = ("GNOMONKIT_DISPATCH_BOARD_TOKEN", "GNOMONKIT_BOARD_ACTION", "GNOMONKIT_PERSONAL_PROFILE",
             "CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE", "GNOMONKIT_PROJECTS_ROOT", "CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT")


@pytest.mark.parametrize("name", PROOF_ENV)
@pytest.mark.parametrize("form", ["%s=x python gnomonkit.py switches", "export %s=x",
                                  "env %s=x python gnomonkit.py usage"])
def test_an_agent_may_not_set_what_the_owners_proof_reads(name, form):
    """The board token's own sources and the projects root the order bounds read: setting one fires."""
    assert guard(form % name) == "env", form % name


def test_other_variables_and_reading_the_switches_stay_quiet():
    for c in ("EXAMPLE_FLAG=1 python gnomonkit.py switches", "python gnomonkit.py switches list --json",
              "export EXAMPLE_FLAG=1"):
        assert guard(c) is None, c


def test_a_failed_undo_keeps_the_undo_button_on_the_board():
    from interjector import board as B
    rid = _forge("blocks-set", {"id": "heredoc", "key": "blocks.heredoc", "old": None, "new": "off"})
    assert G.audit_append({"event": "switch-undo", "id": "d" * 12, "of": rid, "kind": "blocks-set",
                           "via": "board", "what": "undo"}, SW.log_path())
    assert G.audit_append({"event": "switch-failed", "of": "d" * 12}, SW.log_path())
    row = next(x for x in B.switches_view()["log"] if x["id"] == rid)
    assert row["undoable"] and not row["undone"]
    assert next(x for x in SW.view()["changes"] if x["id"] == rid)["undoable"]


def test_a_refusal_without_a_terminal_never_runs_the_session_list(monkeypatch):
    """No terminal: refused before the ancestry is read, so the runtime's session list (a real CLI outside
    tests) is never started by a refusal."""
    RUN.update(claude=True)
    ran = []
    monkeypatch.setattr(G, "runtime_sessions", lambda: ran.append(1) or [])
    for argv in (["blocks", "set", "heredoc", "off"], ["trust", "sync"], ["switches", "seen", "all"]):
        assert cli(*argv) == 2, argv
    assert ran == [] and log() == []


# ---- the delta reviews: an order's bound comes from the grants file alone, a pattern target, a failed Seen ---
WIDER_ENV = ("GNOMONKIT_PROJECTS_ROOT", "CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", "GNOMONKIT_PERSONAL_PROFILE",
             "CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE")


def _wider(home, monkeypatch, tmp_path):
    """Everything an agent could write, set to a wider folder than the hub's parent: a profile and the
    onboarding record naming it, and every root and profile environment name."""
    wide = tmp_path / "wider.toml"
    wide.write_text('[projects]\nroot = "%s"\n' % G.resolve(tmp_path).replace("\\", "/"), encoding="utf-8")
    home.mkdir(parents=True, exist_ok=True)
    (home / "onboarding.json").write_text(json.dumps({"profile_option": str(wide)}), encoding="utf-8")
    Path(os.environ["GNOMONKIT_PERSONAL_PROFILE"]).write_text(wide.read_text(encoding="utf-8"), encoding="utf-8")
    for name in WIDER_ENV:
        monkeypatch.setenv(name, str(wide) if "PROFILE" in name else str(tmp_path))


@pytest.mark.parametrize("name", WIDER_ENV + ("profile", "onboarding"))
def test_an_order_outside_the_orchestrators_parent_is_refused_whatever_else_says(name, home, monkeypatch, work,
                                                                                 tmp_path, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    as_session(monkeypatch, HUB_ID)
    _wider(home, monkeypatch, tmp_path)
    for other in WIDER_ENV:
        if other != name:
            monkeypatch.delenv(other)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(outside), "--actions", "spawn") == 2
    err = capsys.readouterr().err
    assert "not a folder directly inside" in err and "Switches: grants" in err
    assert [r["kind"] for r in changes() if r["kind"].startswith("grants")] == ["grants-add"] * 2


def test_a_sibling_of_the_orchestrators_project_is_accepted_and_nothing_else_is_read(home, monkeypatch, work,
                                                                                    tmp_path):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    as_session(monkeypatch, HUB_ID)
    _wider(home, monkeypatch, tmp_path)
    assert _hub_order("--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn") == 0
    assert G.load().grants[-1].source["to"] == [G.resolve(work / "alpha")]


def test_a_folder_two_levels_down_is_refused(home, monkeypatch, work, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    inner = work / "alpha" / "inner"
    inner.mkdir()
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(inner), "--actions", "spawn") == 2
    assert "not a folder directly inside" in capsys.readouterr().err
    assert len(G.load().grants) == 2


def _link(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def test_a_linked_sibling_that_points_elsewhere_is_refused(home, monkeypatch, work, tmp_path, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    link = work / "gamma"
    try:
        _link(link, outside)
    except OSError as e:
        pytest.skip("this machine can't make a folder link here: %s" % e)
    assert os.path.isdir(link)
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(link), "--actions", "spawn") == 2
    assert "not a folder directly inside" in capsys.readouterr().err
    assert len(G.load().grants) == 2


def test_an_order_with_no_orchestrator_in_the_grants_file_is_refused(home, monkeypatch, work, capsys):
    """No grants file is test_an_order_never_writes_the_first_grants_file; a file that names no orchestrator
    project, or names another one, is refused here."""
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work, named=False)
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn") == 2
    assert "names no orchestrator project" in capsys.readouterr().err
    phone(monkeypatch)
    assert cli("grants", "add", "--from", str(work / "beta"), "--to", str(work / "alpha"), "--actions",
               "spawn,message", "--from-board") == 0
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn") == 2
    assert "as the orchestrator project, not" in capsys.readouterr().err
    assert len(G.load().grants) == 2


@pytest.mark.parametrize("to", ["%s/*/", "%s/**/", "%s/*/alpha", "%s/alpha*"])
def test_an_order_target_is_never_a_pattern_however_spelled(to, home, monkeypatch, work, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", to % G.resolve(work), "--actions", "spawn") == 2
    err = capsys.readouterr().err
    assert ("not a pattern" in err and "Switches: grants" in err) or "a wildcard may only end a path" in err
    assert [r["kind"] for r in changes() if r["kind"].startswith("grants")] == ["grants-add"] * 2


def test_seen_reports_a_log_it_could_not_write(monkeypatch, capsys):
    phone(monkeypatch)
    rid = "e" * 12
    assert G.audit_append({"event": "switch-change", "id": rid, "kind": "grants-add", "via": "order",
                           "what": "x", "session": HUB_ID, "order": ORDER}, SW.log_path())
    monkeypatch.setattr(G, "audit_append", lambda *a, **k: False)
    capsys.readouterr()
    assert cli("switches", "seen", rid, "--from-board") == 2
    out, err = capsys.readouterr()
    assert "Marked as seen" not in out and "could not be logged" in err




@pytest.mark.parametrize("command", [
    "f() { export CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE=/tmp/p.toml; }; f",
    "f() { GNOMONKIT_PERSONAL_PROFILE=/tmp/p.toml; }; f",
    "function f { export GNOMONKIT_HOME=/tmp; }; f",
    "{ CLAUDE_CODE_SESSION_ID=x; }",
    "for i in 1; do export CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT=/tmp; done",
    "while true; do export GNOMONKIT_HOME=/tmp; break; done",
    "until false; do GNOMONKIT_HOME=/tmp; done",
    "if true; then GNOMONKIT_HOME=/tmp; fi",
    "if false; then :; else GNOMONKIT_HOME=/tmp; fi",
    "if false; then :; elif true; then GNOMONKIT_HOME=/tmp; fi",
    "! GNOMONKIT_HOME=/tmp true",
    "( GNOMONKIT_HOME=/tmp )",
    "case x in x) GNOMONKIT_HOME=/tmp;; esac",
    "time -p GNOMONKIT_HOME=/tmp true",
    "time -p -- GNOMONKIT_HOME=/tmp true",
])
def test_a_compound_body_may_not_set_what_the_owners_proof_reads(command):
    assert guard(command) == "env", command


@pytest.mark.parametrize("command", ["f() { echo hi; }; f", "for i in 1 2; do echo $i; done",
                                     "if true; then OTHER=1; fi", "{ X=1; echo $X; }"])
def test_other_compound_bodies_stay_quiet(command):
    assert guard(command) is None, command


def test_an_order_whose_parent_is_the_home_folder_is_refused(home, monkeypatch, work, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work)
    as_session(monkeypatch, HUB_ID)
    monkeypatch.setenv("HOME", str(work))
    monkeypatch.setenv("USERPROFILE", str(work))
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn") == 2
    err = capsys.readouterr().err
    assert "a drive root, the home folder or missing" in err and "Switches: grants" in err
    assert len(G.load().grants) == 2


@pytest.mark.parametrize("raw", ["//host/share", "//host/share/", "//host", "C:/", "/"])
def test_a_drive_or_share_root_is_never_a_parent(raw, monkeypatch):
    monkeypatch.setattr(G.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(G.os.path, "isabs", lambda p: True)
    monkeypatch.setattr(G, "resolve", lambda p: str(p).replace(chr(92), "/"))
    assert G.root_ok(raw) is None, raw
    assert G.root_ok("//host/share/projects") == "//host/share/projects"


def test_the_no_orchestrator_refusal_names_the_grant_to_add(home, monkeypatch, work, capsys):
    fleet(home, work, monkeypatch)
    owners_file(monkeypatch, work, named=False)
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert _hub_order("--from", str(work / "hub"), "--to", str(work / "alpha"), "--actions", "spawn") == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "Switches: grants" in err and "a grant from %s" % (work / "hub") in err
    assert "Usage limits alone does not name it" in err and "terminal" not in err


# ---- the folder permissions monitor's one-tap fixes (#712) -------------------------------------------------------
def _trusted_levels(root, owners=("example-user",)):
    import gk_trust as GT
    path = Path(G.grants_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('version = 1\n\n[[trust]]\nroot = %s\nlevel = "trusted"\nowners = %s\n'
                    % (json.dumps(G.resolve(root)), json.dumps(list(owners))), encoding="utf-8")
    return GT


def test_monitor_fix_forms_become_one_core_command_each():
    from interjector import boardserver as BS
    seed_token()
    assert BS.build("trust-owner", {"root": "/w", "owner": "example-vendor"}) == (
        "core", ["trust", "owner-add", "--root", "/w", "--owner", "example-vendor", "--from-board"])
    assert BS.build("trust-ignore", {"folder": "/w/sdk"}) == ("core", ["trust", "ignore", "/w/sdk", "--from-board"])
    assert BS.build("trust-ignore", {"folder": "/w/sdk", "undo": True}) == (
        "core", ["trust", "ignore", "/w/sdk", "--undo", "--from-board"])


@pytest.mark.parametrize("action, body", [
    ("trust-owner", {"root": "-x", "owner": "a"}), ("trust-owner", {"root": "/w", "owner": "--all"}),
    ("trust-owner", {"root": "/w"}), ("trust-ignore", {"folder": "--undo"}), ("trust-ignore", {}),
])
def test_bad_monitor_fix_input_is_refused(action, body):
    from interjector import boardserver as BS
    with pytest.raises(BS.BadRequest):
        BS.build(action, body)


def test_monitor_fix_posts_need_the_boards_token(board, monkeypatch, work):
    phone(monkeypatch)
    _trusted_levels(work)
    for action, body in (("trust-owner", {"root": str(work), "owner": "example-vendor"}),
                         ("trust-ignore", {"folder": str(work / "beta")})):
        assert board["post"](action, body, token="wrong-" + "x" * 18)[0] == 401
    assert board["calls"] == [] and log() == []


@pytest.mark.parametrize("argv", [
    ["trust", "owner-add", "--root", "/x", "--owner", "example-vendor"],
    ["trust", "ignore", "/x/sdk"],
])
def test_a_session_cannot_make_the_monitor_fixes(argv, monkeypatch, work, capsys):
    """An agent's shell, a session holding a console, and --from-board without the token are all refused."""
    _trusted_levels(work)
    before = Path(G.grants_path()).read_text(encoding="utf-8")
    assert cli(*argv) == 2                                       # an agent's shell: no terminal
    assert "on the board" in capsys.readouterr().err
    RUN.update(claude=True)
    at_terminal(monkeypatch, WORD + "\n")
    assert cli(*argv) == 2                                       # a session with a console is not the owner
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    seed_token()
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "wrong-" + "token-" + "v" * 12)
    assert cli(*argv, "--from-board") == 2                       # a forged board call
    assert Path(G.grants_path()).read_text(encoding="utf-8") == before and log() == []


def test_adding_an_origin_owner_through_the_board_with_undo(board, monkeypatch, work):
    phone(monkeypatch)
    T = _trusted_levels(work)
    assert board["post"]("trust-owner", {"root": str(work), "owner": "example-vendor"})[0] == 200
    root = T.load_levels().roots[0]
    assert root.owners == ["example-user", "example-vendor"] and root.level == "trusted"
    row = changes()[-1]
    assert row["kind"] == "trust-owner-add" and row["loosened"] is True and row["via"] == "board"
    assert board["post"]("trust-owner", {"root": str(work), "owner": "Example-Vendor"})[0] == 200   # already there
    assert len(changes()) == 1
    assert board["post"]("switch-undo", {"id": row["id"]})[0] == 200
    assert T.load_levels().roots[0].owners == ["example-user"]


def test_owner_add_refuses_a_root_that_is_not_trusted(board, monkeypatch, work):
    phone(monkeypatch)
    path = Path(G.grants_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('version = 1\n\n[[trust]]\nroot = %s\nlevel = "per-project"\n' % json.dumps(G.resolve(work)),
                    encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    assert board["post"]("trust-owner", {"root": str(work), "owner": "example-vendor"})[0] == 502
    assert path.read_text(encoding="utf-8") == before


def test_ignoring_a_folder_through_the_board(board, monkeypatch, work):
    import gk_trustwatch as TM
    phone(monkeypatch)
    beta = str(work / "beta")
    assert board["post"]("trust-ignore", {"folder": beta})[0] == 200
    assert list(TM.load_ignores()) == [G.norm(beta)]
    assert board["post"]("trust-ignore", {"folder": beta, "undo": True})[0] == 200
    assert TM.load_ignores() == {}


def test_the_served_board_shows_one_tap_fixes_and_the_file_page_does_not():
    from interjector import board as B
    view = {"findings": [
        {"project": "/w/a", "severity": "broken", "days": 2, "kinds": ["owner-not-listed"], "text": "A",
         "fixes": [{"kind": "owner-not-listed", "root": "/w", "owner": "example-vendor"}]},
        {"project": "/w/b", "severity": "broken", "days": 1, "kinds": ["grants"], "text": "B",
         "fixes": [{"kind": "grants", "orchestrator": "/w/hub", "actions": ["message", "stop"]}]},
        {"project": "/w/c", "severity": "info", "days": 1, "kinds": ["trust"], "text": "C",
         "fixes": [{"kind": "trust", "root": "/w", "depth": 0}]},
        {"project": "/w/gone", "severity": "broken", "days": 1, "kinds": ["folder-missing"], "text": "D",
         "fixes": [{"kind": "folder-missing"}]}], "cleared": []}
    live = B._permissions_section(view, live=True)
    for needle in ('data-sw="trust-owner"', 'data-sw="grants"', 'data-sw="trust-sync"', 'data-sw="trust-ignore"',
                   "example-vendor", "message/stop"):
        assert needle in live, needle
    assert live.count('data-sw="trust-ignore"') == 3            # not on a folder that is gone
    assert "data-sw" not in B._permissions_section(view, live=False)
