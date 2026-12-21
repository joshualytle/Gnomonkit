"""`gnomonkit usage`: show reads; budget, allow, lift and ceiling change the allocation for the owner (the
board's token, or a terminal and the word shown) and for the session holding the orchestrator role, on the
owner's quoted order.

Synthetic data only: a made-up home, Claude config folder, projects and transcripts under pytest's tmp_path.
The hook and the count have their own script, plugins/core/hooks/test_usage_allocation.py.
"""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (str(CORE), str(CORE / "hooks"), str(ROOT / "plugins" / "interjector")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_grants as G  # noqa: E402
import gk_usage as U  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import grants as GC  # noqa: E402

WORD = "confirm-0042"
SCRUB = ("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CONFIG_DIR")
# A synthetic process table: this test process under a shell under pid CLAUDE_PROC, which is the session's Claude
# process when a test runs "as" a session (as_session) and an ordinary program otherwise (the owner's own shell).
CLAUDE_PROC, SHELL_PROC = 990001, 990002
RUN = {"sid": None, "claude": False, "listed": True}
REAL_RUNTIME_SESSIONS = G.runtime_sessions
pytestmark = pytest.mark.real_caller


def _table():
    return [{"pid": os.getpid(), "ppid": SHELL_PROC, "name": "python.exe", "created": 300, "exe": "x"},
            {"pid": SHELL_PROC, "ppid": CLAUDE_PROC, "name": "bash.exe", "created": 200, "exe": "x"},
            {"pid": CLAUDE_PROC, "ppid": 1, "name": "claude.exe" if RUN["claude"] else "explorer.exe",
             "created": 100, "exe": "x"}]


def _listed(*_a):
    return ([{"sessionId": RUN["sid"], "id": RUN["sid"], "pid": CLAUDE_PROC}]
            if RUN["sid"] and RUN["listed"] else [])


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(SCRUB) or k in SESSION_VARS:
            monkeypatch.delenv(k, raising=False)
    RUN.update(sid=None, claude=False, listed=True)
    monkeypatch.setattr(G, "process_table", _table)
    monkeypatch.setattr(G, "runtime_sessions", _listed)
    monkeypatch.setattr(G, "_system_exe", lambda exe, windows=None: bool(exe))   # the location rule: its own tests
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    gk = h / ".gnomonkit"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setattr(GC, "confirm_word", lambda kind="grant": WORD)
    fake = tmp_path / "fake_claude.py"
    fake.write_text("print('[]')\n", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", json.dumps([sys.executable, str(fake)]))
    return gk


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    for name in ("alpha", "beta"):
        (root / name).mkdir(parents=True)
    return root


class Term(io.StringIO):
    def isatty(self):
        return True


class Pipe(io.StringIO):
    def isatty(self):
        return False


def at_terminal(monkeypatch, answers=""):
    out = Term()
    monkeypatch.setattr(C, "_is_console", lambda stream: True)
    monkeypatch.setattr(G, "_console", lambda stream: bool(stream and stream.isatty()))   # the one caller check
    monkeypatch.setattr(sys, "stdin", Term(answers))
    monkeypatch.setattr(sys, "stdout", out)
    return out


def cli(*argv):
    """One command as its own process: who it is is decided afresh, from the environment the test set (the
    entry point removes the proof from it, so it is put back for the next command)."""
    held = {n: os.environ[n] for n in G.PROOF_NAMES if n in os.environ}
    G.forget_caller()
    try:
        return gnomonkit.main(list(argv))
    finally:
        os.environ.update(held)
        G.forget_caller()


def child_env(home):
    e = {k: v for k, v in os.environ.items() if not k.startswith(SCRUB) and k not in SESSION_VARS}
    e.update(HOME=os.environ["HOME"], USERPROFILE=os.environ["USERPROFILE"], GNOMONKIT_HOME=str(home),
             CLAUDE_CONFIG_DIR=os.environ["CLAUDE_CONFIG_DIR"])
    return e


def transcript(folder, inp):
    d = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "proj"
    d.mkdir(parents=True, exist_ok=True)
    line = {"type": "assistant", "cwd": str(folder),
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
            "message": {"id": "m-%s-%d" % (Path(folder).name, inp), "model": "claude-opus-5-5",
                        "usage": {"input_tokens": inp, "output_tokens": 0}}}
    with open(d / "s1.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def audit():
    with open(G.audit_path("usage"), encoding="utf-8") as fh:
        return [json.loads(x) for x in fh]


@pytest.mark.parametrize("argv", [["usage", "budget", "500", "usd"], ["usage", "allow", "/x/alpha", "70"],
                                  ["usage", "lift", "/x/alpha"], ["usage", "ceiling", "all", "90"],
                                  ["usage", "ceiling", "/x/alpha", "none"]])
def test_writing_commands_refuse_through_a_pipe(argv, home):
    """What an agent's shell looks like: stdin and stdout are pipes."""
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), *argv], input="%s\n" % WORD,
                       capture_output=True, text=True, encoding="utf-8", env=child_env(home),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 2, r.stderr
    assert "refused" in r.stderr and "board" in r.stderr and "terminal" not in r.stderr
    assert not os.path.exists(U.alloc_path())


def test_a_terminal_on_one_side_only_is_not_enough(home, monkeypatch):
    monkeypatch.setattr(sys, "stdin", Pipe(WORD + "\n"))
    monkeypatch.setattr(sys, "stdout", Term())
    assert cli("usage", "budget", "500", "usd") == 2
    assert not os.path.exists(U.alloc_path())


def test_budget_allow_and_lift_at_a_terminal(home, monkeypatch, work):
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "budget", "1000", "tokens") == 0
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "allow", str(work / "alpha"), "70") == 0
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "allow", str(work / "beta"), "20%") == 0
    a = U.load()
    assert a.ok and a.budget == 1000 and a.unit == "tokens"
    assert [(p["folder"], p["share"]) for p in a.projects] == [(str(work / "alpha"), 70), (str(work / "beta"), 20)]
    before = Path(U.alloc_path()).read_text(encoding="utf-8")
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "lift", str(work / "alpha")) == 0
    a = U.load()
    assert a.lifted(str(work / "alpha"), U.week_id()) and not a.lifted(str(work / "beta"), U.week_id())
    assert Path(U.alloc_path() + ".bak").read_text(encoding="utf-8") == before
    assert [x["event"] for x in audit()] == ["usage-budget", "usage-allow", "usage-allow", "usage-lift"]
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "allow", str(work / "beta"), "none") == 0
    assert [p["folder"] for p in U.load().projects] == [str(work / "alpha")]


def test_the_wrong_word_changes_nothing(home, monkeypatch):
    at_terminal(monkeypatch, "confirm-9999\n")
    assert cli("usage", "budget", "500", "usd") == 2
    assert not os.path.exists(U.alloc_path())


def test_shares_above_100_are_refused(home, monkeypatch, work):
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "allow", str(work / "alpha"), "70") == 0
    before = Path(U.alloc_path()).read_text(encoding="utf-8")
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "allow", str(work / "beta"), "40") == 2
    assert Path(U.alloc_path()).read_text(encoding="utf-8") == before


def test_lift_needs_a_share(home, monkeypatch, work):
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "lift", str(work / "alpha")) == 2


def test_a_lift_for_a_past_week_is_dropped_on_the_next_write(home, monkeypatch, work):
    os.makedirs(home)
    Path(U.alloc_path()).write_text('version = 1\n[[project]]\nfolder = %s\nshare = 50\n[[lift]]\nfolder = %s\n'
                                    'week = "2001-W01"\n' % ((json.dumps(str(work / "alpha")),) * 2),
                                    encoding="utf-8")
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "budget", "100", "usd") == 0
    assert not U.load().data.get("lift")


def test_show_lists_shares_and_use(home, monkeypatch, work, capsys):
    os.makedirs(home)
    Path(U.alloc_path()).write_text('version = 1\n[budget]\nweekly = 1000\nunit = "tokens"\n[[project]]\n'
                                    'folder = %s\nshare = 50\n' % json.dumps(str(work / "alpha")), encoding="utf-8")
    transcript(work / "alpha", 450)
    transcript(work / "beta", 999)
    assert cli("usage", "show", "--json") == 0
    r = json.loads(capsys.readouterr().out)
    [p] = r["projects"]
    assert p["used"] == 450 and p["cap"] == 500 and p["state"] == "warn"
    assert cli("usage") == 0
    out = capsys.readouterr().out
    assert "alpha" in out and "450 tokens of 500 tokens" in out and "warn" in out


def plan_meter(seven, reset):
    os.makedirs(os.path.dirname(U.meter_path()), exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(reset))
    Path(U.meter_path()).write_text(json.dumps({"v": 1, "at": int(time.time() * 1000), "limits": [
        {"kind": "seven_day", "percentUsed": seven, "resetsAt": stamp}]}), encoding="utf-8")


def test_show_a_plan_budget_from_the_meter(home, work, capsys):
    os.makedirs(home)
    Path(U.alloc_path()).write_text('version = 1\n[budget]\nweekly = 50\nunit = "plan"\n[[project]]\n'
                                    'folder = %s\nshare = 100\n' % json.dumps(str(work / "alpha")), encoding="utf-8")
    transcript(work / "alpha", 750_000)
    transcript(work / "beta", 250_000)
    reset = (int(time.time()) // 60) * 60 + 2 * 86400
    plan_meter(40, reset)
    assert cli("usage", "show", "--json") == 0
    r = json.loads(capsys.readouterr().out)
    assert r["source"] == "meter" and r["plan_pct"] == 40 and r["meter"]["seven_day"]["pct"] == 40
    assert r["week"] == U.plan_id(reset)
    [p] = r["projects"]
    assert abs(p["used"] - 30) < 1e-6 and p["cap"] == 50 and p["state"] == "ok"
    assert cli("usage") == 0
    out = capsys.readouterr().out
    assert "Plan meter: 7-day limit 40.0% used" in out and "30.0% of 50.0%" in out


def test_a_plan_budget_above_100_is_refused(home, monkeypatch):
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "budget", "150", "plan") == 2
    assert not os.path.exists(U.alloc_path())
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "budget", "60", "plan") == 0
    assert U.load().unit == "plan"


def test_show_with_no_file(home, capsys):
    assert cli("usage") == 0
    assert "no project is limited" in capsys.readouterr().out


def test_ceilings_at_a_terminal(home, monkeypatch, work, capsys):
    """`usage ceiling` sets, changes and removes a project's ceiling and the one for every project, with no
    budget needed; the file stays valid and each change is audited."""
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", str(work / "alpha"), "40") == 0
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "85%") == 0
    a = U.load()
    assert a.ok and U.ceilings(a) == {"all": 85, "warn_points": U.CEILING_WARN_POINTS,
                                      "projects": [{"folder": str(work / "alpha"), "at": 40}]}
    assert a.projects == []                                  # no share: the allocation hook limits nothing
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", str(work / "alpha"), "45") == 0
    assert U.ceilings(U.load())["projects"] == [{"folder": str(work / "alpha"), "at": 45}]
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "none") == 0
    assert U.ceilings(U.load())["all"] is None
    assert [x["event"] for x in audit()] == ["usage-ceiling"] * 4
    for bad in ("0", "101", "lots"):
        at_terminal(monkeypatch, WORD + "\n")
        assert cli("usage", "ceiling", "all", bad) == 2
    at_terminal(monkeypatch, "confirm-9999\n")
    assert cli("usage", "ceiling", str(work / "beta"), "50") == 2
    assert [c["folder"] for c in U.ceilings(U.load())["projects"]] == [str(work / "alpha")]


def test_show_lists_ceilings_against_the_meter(home, work, capsys):
    os.makedirs(home)
    Path(U.alloc_path()).write_text('version = 1\n[ceilings]\nall = 90\n[[ceiling]]\nfolder = %s\nat = 50\n'
                                    '[[ceiling]]\nfolder = %s\nat = 75\n'
                                    % (json.dumps(str(work / "alpha")), json.dumps(str(work / "beta"))),
                                    encoding="utf-8")
    assert cli("usage", "show", "--json") == 0
    rows = json.loads(capsys.readouterr().out)["ceilings"]
    assert [(r["folder"], r["at"], r["level"]) for r in rows] == [
        (str(work / "alpha"), 50, None), (str(work / "beta"), 75, None), ("all", 90, None)]
    plan_meter(72, (int(time.time()) // 60) * 60 + 86400)
    assert cli("usage", "show", "--json") == 0
    rows = json.loads(capsys.readouterr().out)["ceilings"]
    assert [r["level"] for r in rows] == ["stop", "warn", "ok"]
    assert cli("usage") == 0
    out = capsys.readouterr().out
    assert "Ceilings" in out and "STOP" in out and "every project" in out


def test_bad_ceilings_make_the_file_invalid():
    assert U.check({"ceilings": {"all": 0}}) and U.check({"ceilings": {"warn_points": 100}})
    assert U.check({"ceiling": [{"folder": "relative/path", "at": 50}]})
    a = os.path.abspath("/x/a")
    assert U.check({"ceiling": [{"folder": a, "at": 50}, {"folder": a, "at": 60}]})
    assert U.check({"ceilings": {"all": 90, "warn_points": 3}, "ceiling": [{"folder": a, "at": 50}]}) == []
    assert U.ceiling_level(50, 50, 5) == "stop" and U.ceiling_level(46, 50, 5) == "warn" \
        and U.ceiling_level(44.9, 50, 5) == "ok"


# ---- the phone route: the owner's paired phone sets the every-project stop line -------------------
BOARD_TOKEN = "board-token-" + "z" * 16


def seed_token():
    """The board server's own token file, as the server leaves it."""
    p = os.path.join(G.gnomonkit_home(), "interjector", "board_token")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8").write(BOARD_TOKEN)


def test_phone_route_sets_and_lowers_the_ceiling(home, monkeypatch):
    seed_token()
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", BOARD_TOKEN)
    assert cli("usage", "ceiling", "all", "90", "--from-board") == 0          # no terminal, no word typed
    assert U.ceilings(U.load())["all"] == 90
    assert cli("usage", "ceiling", "all", "80", "--from-board") == 0
    assert U.ceilings(U.load())["all"] == 80
    log = audit()
    assert [(x["event"], x["at"], x["via"]) for x in log] == [("usage-ceiling", 90, "board"),
                                                              ("usage-ceiling", 80, "board")]
    assert BOARD_TOKEN not in open(G.audit_path("usage"), encoding="utf-8").read()


@pytest.mark.parametrize("token", [None, "wrong-token-value"])
def test_a_session_calling_the_phone_route_is_refused(home, monkeypatch, token, capsys):
    seed_token()
    if token:
        monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", token)
    else:
        monkeypatch.delenv("GNOMONKIT_BOARD_ACTION", raising=False)
    assert cli("usage", "ceiling", "all", "90", "--from-board") == 2
    assert "board server's token" in capsys.readouterr().err
    assert not os.path.exists(U.alloc_path())


def as_owner_phone(monkeypatch):
    seed_token()
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", BOARD_TOKEN)


def test_phone_route_sets_every_limit_and_removes_them(home, monkeypatch, work):
    as_owner_phone(monkeypatch)
    a = str(work / "alpha")
    assert cli("usage", "budget", "100", "plan", "--from-board") == 0
    assert cli("usage", "allow", a, "40", "--from-board") == 0
    assert cli("usage", "ceiling", "all", "85", "--from-board") == 0
    assert cli("usage", "ceiling", a, "40", "--from-board") == 0
    assert cli("usage", "lift", a, "--from-board") == 0
    d = U.load().data
    assert d["budget"]["weekly"] == 100 and d["project"][0]["share"] == 40 and d["lift"][0]["folder"] == a
    assert U.ceilings(U.load())["all"] == 85 and len(U.ceilings(U.load())["projects"]) == 1
    assert cli("usage", "ceiling", "all", "none", "--from-board") == 0
    assert cli("usage", "ceiling", a, "none", "--from-board") == 0
    assert cli("usage", "allow", a, "none", "--from-board") == 0
    d = U.load().data
    assert not d.get("project") and U.ceilings(U.load())["all"] is None and not U.ceilings(U.load())["projects"]
    assert {x["via"] for x in audit()} == {"board"}


@pytest.mark.parametrize("op", [["budget", "50", "plan"], ["allow", "/x/alpha", "40"], ["lift", "/x/alpha"],
                                ["ceiling", "all", "90"]])
def test_every_limit_route_refuses_a_session(op, home, monkeypatch):
    seed_token()
    assert cli("usage", *op, "--from-board") == 2
    assert not os.path.exists(U.alloc_path())


def test_board_limit_actions_build_core_commands():
    from interjector import boardserver as BS
    assert BS.build("limits", {"op": "ceiling", "folder": "all", "value": 90})[1] == [
        "usage", "ceiling", "all", "90", "--from-board"]
    assert BS.build("limits", {"op": "allow", "folder": "/p/a", "value": "none"})[1][3] == "none"
    assert BS.build("limits", {"op": "lift", "folder": "/p/a"})[1] == ["usage", "lift", "/p/a", "--from-board"]
    assert BS.build("limits", {"op": "budget", "value": 80, "unit": "plan"})[1][:4] == ["usage", "budget", "80", "plan"]
    assert BS.build("orders", {"on": True, "session": "abc-1"})[1] == ["usage", "orders", "on", "abc-1", "--from-board"]
    assert BS.build("orders", {"on": True})[1] == ["usage", "orders", "on", "--from-board"]
    assert BS.build("orders", {"on": True, "project": "/p/hub"})[1][3] == "/p/hub"
    assert BS.build("orders", {"on": False})[1] == ["usage", "orders", "off", "--from-board"]
    assert BS.build("limit-undo", {"id": "abc123"})[1] == ["usage", "undo", "abc123", "--from-board"]
    assert BS.build("limit-seen", {"id": "all"})[1] == ["usage", "seen", "all", "--from-board"]
    for act, bad in (("limits", {"op": "x"}), ("limits", {"op": "ceiling", "folder": "all", "value": 0}),
                     ("limits", {"op": "budget", "value": 5, "unit": "eur"}), ("orders", {"on": "yes"}),
                     ("limit-undo", {}), ("limit-undo", {"id": "all"}), ("limit-seen", {"id": "a b"})):
        with pytest.raises(BS.BadRequest):
            BS.build(act, bad)


def test_board_page_shows_the_limits_form_and_the_log(home, monkeypatch):
    from interjector import board as B
    as_owner_phone(monkeypatch)
    cli("usage", "ceiling", "all", "88", "--from-board")
    uo = B.usage_orders_view()
    assert uo["log"][0]["event"] == "ceiling" and uo["log"][0]["via"] == "board" and uo["on"]
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert 'id="limform"' in page and 'id="ordform"' in page and "by board" in page
    assert 'id="limform"' not in B.render({"generated": 0, "counts": {}, "sessions": []})


def test_board_data_carries_usage_orders_and_the_limits_in_force(home, monkeypatch, work):
    """/board.json and the page read board["usage_orders"]; without it the switch shows off and the phone app
    cannot show it at all."""
    from interjector import board as B
    monkeypatch.setattr(B, "fetch_all", lambda *a, **k: ([], None))
    as_owner_phone(monkeypatch)
    a = str(work / "alpha")
    assert cli("usage", "budget", "100", "plan", "--from-board") == 0
    assert cli("usage", "allow", a, "40", "--from-board") == 0
    assert cli("usage", "ceiling", "all", "88", "--from-board") == 0
    assert cli("usage", "ceiling", a, "70", "--from-board") == 0
    assert cli("usage", "orders", "on", a, "--from-board") == 0
    board = B.collect(hosts=False, queue=False)
    uo = board["usage_orders"]
    assert uo["on"] is True and uo["project"] == a
    assert uo["log"][0]["event"] == "orders" and uo["log"][0]["via"] == "board"
    lim = uo["limits"]
    assert lim["ceiling_all"] == 88 and lim["budget"] == 100 and lim["unit"] == "plan"
    assert [c["at"] for c in lim["ceilings"]] == [70] and lim["shares"][0]["share"] == 40
    # No board token in the data (the switches' token-access list names variables, never values).
    assert "token" not in json.dumps({k: v for k, v in board.items() if k != "switches"}).lower()
    assert BOARD_TOKEN not in json.dumps(board)
    page = B.render(board, live="tok")
    assert "on (the primary of %s; you picked it here)" % a in page and "stop line 88% for every project" in page
    assert cli("usage", "orders", "off", "--from-board") == 0
    assert B.collect(hosts=False, queue=False)["usage_orders"]["on"] is False


@pytest.mark.parametrize("argv", [["usage", "ceiling", "all", "95"], ["usage", "ceiling", "all", "none"],
                                  ["usage", "budget", "0", "plan"], ["usage", "ceiling", "all", "95", "--from-board"]])
def test_loosening_by_an_agent_is_still_refused(argv, home):
    """An agent's shell (pipes, no board token) can neither raise nor remove the line."""
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), *argv], input="%s\n" % WORD,
                       capture_output=True, text=True, encoding="utf-8", env=child_env(home), timeout=60)
    assert r.returncode == 2 and not os.path.exists(U.alloc_path())


def test_show_says_when_no_ceiling_is_set(home, capsys):
    assert cli("usage") == 0
    assert "No ceiling is set" in capsys.readouterr().out


# --- the orchestrator role: the primary of the project the owner picked carries out the owner's limit orders ------
from gnomonkit_cmds import usage as M  # noqa: E402

HUB_ID, HUB2_ID, ALPHA_ID, SUB_ID = "sess-hub-0001", "sess-hub-0002", "sess-alpha-01", "sess-sub-0001"


def roles(home, records):
    d = home / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "roles.json").write_text(json.dumps(records), encoding="utf-8")


def fleet(home, work, **hub):
    """A made-up fleet: the hub project's primary, alpha's primary (reporting to the hub) and a sub in the hub."""
    (work / "hub").mkdir(exist_ok=True)
    recs = {
        HUB_ID: dict({"role": "primary", "project": str(work / "hub"), "name": "hub:main", "sessionId": HUB_ID,
                      "started": "2026-01-01T00:00:00Z"}, **hub),
        ALPHA_ID: {"role": "primary", "project": str(work / "alpha"), "name": "alpha:main", "sessionId": ALPHA_ID,
                   "orchestrator": "hub:main", "orchestrator_id": HUB_ID, "started": "2026-01-01T00:00:00Z"},
        SUB_ID: {"role": "sub", "project": str(work / "hub"), "name": "sub:hub/task", "sessionId": SUB_ID,
                 "parent_id": HUB_ID, "started": "2026-01-01T00:00:00Z"},
    }
    roles(home, recs)
    return recs


def as_session(monkeypatch, sid):
    """Run as session `sid`: its Claude process is this test's ancestor and the session list names it."""
    RUN.update(sid=sid, claude=True)
    monkeypatch.delenv("GNOMONKIT_BOARD_ACTION", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)


def pick(monkeypatch, project):
    """The owner picks the orchestrator project on the board."""
    as_owner_phone(monkeypatch)
    assert cli("usage", "orders", "on", str(project), "--from-board") == 0


ORDER = "keep every project under eighty percent this week"


def test_the_switch_is_on_by_default_and_a_session_cannot_change_it(home, monkeypatch, capsys):
    o = U.orders()
    assert o["on"] is True and o["set"] is False
    seed_token()
    assert cli("usage", "orders", "off") == 2                                # no flag
    assert cli("usage", "orders", "off", "--from-board") == 2                # no token
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "wrong-token-value")
    assert cli("usage", "orders", "off", "--from-board") == 2                # wrong token
    assert not os.path.exists(U.orders_path()) and U.orders()["on"] is True


def test_the_orchestrator_sets_a_stop_line_on_the_owners_order(home, monkeypatch, work, capsys):
    """From an agent shell (a pipe, no board token): set, shown, logged with the order, on the board, undone."""
    from interjector import board as B
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0
    assert U.ceilings(U.load())["all"] == 80
    capsys.readouterr()
    assert cli("usage", "show") == 0
    out = capsys.readouterr().out
    assert "80%  every project" in out and "on the owner's order hub:main, the primary of" in out
    assert "the owner picked that project on the board" in out
    row = audit()[-1]
    assert row["event"] == "usage-ceiling" and row["via"] == "order" and row["session"] == HUB_ID
    assert row["order"] == ORDER and row["old"] is None and row["new"] == 80 and row["loosened"] is False
    uo = B.usage_orders_view()
    assert uo["on"] is True and uo["orchestrator"] == "hub:main"
    x = uo["log"][0]
    assert x["id"] == row["id"] and x["via"] == "order" and x["order"] == ORDER and x["undoable"]
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert 'data-act="limit-undo" data-id="%s"' % row["id"] in page and "by the orchestrator" in page
    assert cli("usage", "undo", row["id"]) == 2                              # undo is the owner's
    as_owner_phone(monkeypatch)
    assert cli("usage", "undo", row["id"], "--from-board") == 0
    assert U.ceilings(U.load())["all"] is None
    assert audit()[-1]["event"] == "usage-undo" and audit()[-1]["of"] == row["id"]
    assert cli("usage", "undo", row["id"], "--from-board") == 2              # once
    assert not B.usage_orders_view()["log"][1]["undoable"]


def test_the_orchestrator_must_quote_the_order(home, monkeypatch, work, capsys):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80") == 2
    assert cli("usage", "ceiling", "all", "80", "--order", "   ") == 2
    assert "--order" in capsys.readouterr().err and not os.path.exists(U.alloc_path())


def test_a_replaced_orchestrator_primary_keeps_the_role(home, monkeypatch, work):
    recs = fleet(home, work, retired=True)
    recs[HUB2_ID] = {"role": "primary", "project": str(work / "hub"), "name": "hub:main-v2", "sessionId": HUB2_ID,
                     "started": "2026-01-02T00:00:00Z"}
    roles(home, recs)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB2_ID)                                         # a new id, the same role
    assert cli("usage", "ceiling", "all", "75", "--order", ORDER) == 0
    as_session(monkeypatch, HUB_ID)                                          # the retired one has lost it
    assert cli("usage", "ceiling", "all", "70", "--order", ORDER) == 2
    assert U.ceilings(U.load())["all"] == 75


def test_a_primary_in_a_worktree_of_the_picked_project_still_holds_the_role(home, monkeypatch, work):
    recs = fleet(home, work)
    recs[HUB_ID]["project"] = str(work / "hub.worktrees" / "task")
    roles(home, recs)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "75", "--order", ORDER) == 0


@pytest.mark.parametrize("sid", [SUB_ID, ALPHA_ID, "sess-unknown-1"])
def test_a_sub_and_other_projects_primaries_are_refused_and_told_who_may(sid, home, monkeypatch, work, capsys):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, sid)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    err = capsys.readouterr().err
    assert "hub:main" in err and "Report the order to it" in err and "terminal" not in err
    assert not os.path.exists(U.alloc_path())


def test_with_the_switch_off_the_orchestrator_is_refused_and_told_where_it_is(home, monkeypatch, work, capsys):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    assert cli("usage", "orders", "off", "--from-board") == 0
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    err = capsys.readouterr().err
    assert "switched the orchestrator's limit orders off on the board" in err and "terminal" not in err
    as_owner_phone(monkeypatch)
    assert cli("usage", "orders", "on", "--from-board") == 0                 # back on: the pick is kept
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0


def test_with_nothing_picked_no_session_holds_the_role_whatever_agents_wrote(home, monkeypatch, work, capsys):
    """Self-assignment through what an agent can write: the profile, an environment variable, or who is
    recorded as reporting to whom. None of them names the orchestrator project; only the owner's pick or the grants do."""
    from interjector import board as B
    fleet(home, work)
    prof = Path(G._personal_profile())
    prof.parent.mkdir(parents=True, exist_ok=True)
    prof.write_text('[dispatch]\norchestrator_project = "%s"\n' % str(work / "alpha").replace("\\", "/"),
                    encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ORCHESTRATOR_PROJECT", str(work / "alpha"))
    for sid in (ALPHA_ID, HUB_ID):
        as_session(monkeypatch, sid)
        assert cli("usage", "ceiling", "all", "100", "--order", "x") == 2
        err = capsys.readouterr().err
        assert "No orchestrator project is known" in err and "no orchestration grants file" in err
        assert "board" in err and "terminal" not in err
    assert U.orchestrator_project() == ("", None) and not os.path.exists(U.alloc_path())
    assert U.suggested_project() == str(work / "hub")                        # a suggestion for the pick, no more
    uo = B.usage_orders_view()
    assert uo["project"] == "" and uo["suggested"] == str(work / "hub")
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert "no orchestrator project is known" in page and "(suggested)" in page and 'name="project"' in page


def test_the_profile_has_no_orchestrator_setting_to_set(home, monkeypatch, tmp_path, capsys):
    """`profile set` is open to agents, so no profile key may name the orchestrator project."""
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE", str(tmp_path / "personal.toml"))
    assert not any(s.key == "dispatch.orchestrator_project" for s in C.SCHEMA)
    assert cli("profile", "set", "dispatch.orchestrator_project=" + str(tmp_path)) != 0
    assert "orchestrator_project" not in ((tmp_path / "personal.toml").read_text(encoding="utf-8")
                                          if (tmp_path / "personal.toml").exists() else "")


def test_a_project_is_matched_by_its_full_folder_never_by_its_name(home, monkeypatch, work):
    other = work / "elsewhere" / "hub"
    other.mkdir(parents=True)
    fleet(home, work)
    pick(monkeypatch, other)                                                 # the same folder name, elsewhere
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    as_owner_phone(monkeypatch)                                              # a bare name can't be picked
    assert cli("usage", "orders", "on", "hub", "--from-board") == 2
    assert U.orders()["project"] == str(other)
    assert not U._same_project(str(work / "hub"), "hub")


def test_the_board_pick_names_the_orchestrator_project(home, monkeypatch, work):
    fleet(home, work)
    pick(monkeypatch, work / "alpha")
    assert U.orchestrator_project()[1] == "board"
    as_session(monkeypatch, ALPHA_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0
    as_owner_phone(monkeypatch)
    assert cli("usage", "orders", "on", HUB_ID, "--from-board") == 0           # an older page names a session
    assert U.norm(U.orchestrator_project()[0]) == U.norm(str(work / "hub"))


def test_an_older_switch_file_is_still_read(home, monkeypatch, work):
    fleet(home, work)
    Path(U.orders_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(U.orders_path()).write_text(json.dumps({"on": True, "session": HUB_ID}), encoding="utf-8")
    assert U.orders()["on"] and U.orchestrator_project() == (str(work / "hub"), "board")
    assert U.orchestrator(HUB_ID)["ok"] and not U.orchestrator(ALPHA_ID)["ok"]
    Path(U.orders_path()).write_text(json.dumps({"on": True, "session": "sess-gone-01"}), encoding="utf-8")
    assert U.orchestrator(HUB_ID)["why"] == "no-project"                    # a session no longer on record
    Path(U.orders_path()).write_text(json.dumps({"on": False, "session": HUB_ID}), encoding="utf-8")
    assert U.orchestrator(HUB_ID)["why"] == "off"
    Path(U.orders_path()).write_text("not json", encoding="utf-8")          # unreadable: off, never on
    assert U.orders()["on"] is False


def test_the_orchestrator_raises_and_removes_limits_on_the_owners_order_and_the_board_flags_them(home, monkeypatch,
                                                                                                  work, capsys):
    """The caller is found by process ancestry, so the orchestrator changes limits both ways on the owner's order.
    Each change is logged with the order; a loosening is flagged on the board until the owner has seen it."""
    from interjector import board as B
    fleet(home, work)
    a = str(work / "alpha")
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0      # sets a line: tightens
    assert cli("usage", "allow", a, "40", "--order", ORDER) == 0
    for argv in (["ceiling", "all", "90"], ["ceiling", "all", "none"], ["allow", a, "50"], ["lift", a],
                 ["allow", a, "none"], ["budget", "100", "plan"], ["budget", "0", "plan"]):
        assert cli("usage", *argv, "--order", ORDER) == 0, argv
    d = U.load().data
    assert U.ceilings(U.load())["all"] is None and not d.get("project") and d["budget"]["weekly"] == 0
    assert d["lift"][0]["folder"] == a
    rows = [r for r in audit() if r["event"] != "usage-orders"]
    assert len(rows) == 9 and all(r["via"] == "order" and r["session"] == HUB_ID and r["order"] == ORDER
                                  for r in rows)
    assert [r["loosened"] for r in rows] == [False, False, True, True, True, True, True, False, True]
    uo = B.usage_orders_view()
    assert uo["unseen"] == 9
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert "loosened by the orchestrator" in page and 'data-act="limit-undo"' in page
    capsys.readouterr()
    assert cli("usage", "show") == 0
    assert "raising or lowering them" in capsys.readouterr().out


def test_a_sub_forging_the_orchestrators_session_id_is_refused(home, monkeypatch, work, capsys):
    """A sub reads roles.json, takes its parent's id, and runs the command with that id in CLAUDE_CODE_SESSION_ID,
    from the shell, from a saved script and by importing the module. Its ancestry is still the sub's own session,
    so the variable disagrees and the caller is unknown: refused, nothing changed."""
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_owner_phone(monkeypatch)
    assert cli("usage", "ceiling", "all", "60", "--from-board") == 0
    parent = json.loads((home / "dispatch" / "roles.json").read_text(encoding="utf-8"))[SUB_ID]["parent_id"]
    assert parent == HUB_ID
    as_session(monkeypatch, SUB_ID)
    assert cli("usage", "ceiling", "all", "100", "--order", ORDER) == 2        # as itself: not the orchestrator
    assert "Only the orchestrator session" in capsys.readouterr().err
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", parent)                       # the forged variable
    assert cli("usage", "ceiling", "all", "100", "--order", ORDER) == 2
    assert "not the session that started it" in capsys.readouterr().err
    script = work / "spoof.py"
    script.write_text(
        "import os, sys\nos.environ['CLAUDE_CODE_SESSION_ID'] = %r\n"
        "sys.path.insert(0, %r)\nimport gnomonkit\n"
        "sys.exit(gnomonkit.main(['usage', 'ceiling', 'all', '100', '--order', 'x']))\n"
        % (parent, str(Path(gnomonkit.__file__).parent)), encoding="utf-8")
    code = compile(script.read_text(encoding="utf-8"), str(script), "exec")
    with pytest.raises(SystemExit) as e:
        exec(code, {"__name__": "__main__"})                                  # a saved script, the forged id
    assert e.value.code == 2
    for via in ("order", "board", "terminal"):                                 # a direct import of the module
        ev = {"event": "usage-ceiling", "id": "spoof-" + via, "via": via, "session": parent, "order": ORDER,
              "old": 60, "new": 100}
        with pytest.raises(C.CommandError, match="refused"):
            M.apply("ceiling", "all", 60, 100, ev)
        with pytest.raises(C.CommandError, match="refused"):
            M.save(dict(U.load().data, ceilings={"all": 100}), ev)
    assert U.ceilings(U.load())["all"] == 60


@pytest.mark.parametrize("pid_hint", ["", "424242"])
def test_a_variable_with_no_claude_ancestor_or_a_wrong_process_is_refused(pid_hint, home, monkeypatch, work, capsys):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    monkeypatch.delenv("GNOMONKIT_BOARD_ACTION", raising=False)
    if pid_hint:                                                               # the right ancestry, a wrong pid hint
        as_session(monkeypatch, HUB_ID)
        monkeypatch.setenv("CLAUDE_PID", pid_hint)
        want = "not the one that started it"
    else:                                                                      # no Claude ancestor at all
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", HUB_ID)
        want = "no Claude session started this process"
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    assert want in capsys.readouterr().err and not os.path.exists(U.alloc_path())


def test_a_claude_ancestor_the_session_list_does_not_name_is_an_agent_with_no_session(home, monkeypatch, work,
                                                                                    capsys):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    RUN["listed"] = False
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    assert not os.path.exists(U.alloc_path())


def test_caller_reads_the_session_role_and_project_from_the_records(home, monkeypatch, work):
    fleet(home, work)
    as_session(monkeypatch, SUB_ID)
    c = G.caller()
    assert c["session"] == SUB_ID and c["role"] == "sub" and c["via"] == "agent" and not c["problem"]
    assert U.norm(c["project"]) == U.norm(str(work / "hub"))
    RUN.update(sid=None, claude=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert G.caller(terminal=True)["via"] == "terminal"
    assert G.caller(terminal=False)["via"] == "agent"
    assert G.caller(board=True)["via"] == "board"


def test_ancestry_refuses_a_reused_pid(home):
    """A parent that started after its child is a reused pid: the chain stops there."""
    procs = [{"pid": 10, "ppid": 20, "name": "python.exe", "created": 300},
             {"pid": 20, "ppid": 30, "name": "claude.exe", "created": 900},    # started after its child
             {"pid": 30, "ppid": 1, "name": "x.exe", "created": 100}]
    assert [p["pid"] for p in G.ancestors(10, procs)] == [10]
    procs[1]["created"] = 200
    assert [p["pid"] for p in G.ancestors(10, procs)] == [10, 20, 30]
    c = G.caller(procs=procs, entries=[{"sessionId": "s-1", "pid": 20}], pid=10, env={})
    assert c["session"] == "s-1" and c["via"] == "agent"


# --- the terminal route needs an unbroken chain up to a known interactive root -----------------------------------
def _chain(*links, top_ppid=0):
    """A synthetic chain, nearest first: (name, created) pairs; pids are made up at run time."""
    base = 7000 + len(links)
    procs = []
    for i, (name, created) in enumerate(links):
        procs.append({"pid": base + i, "ppid": base + i + 1 if i + 1 < len(links) else top_ppid, "name": name,
                      "created": created, "exe": "x"})
    return procs, base


def _via(procs, pid):
    return G.caller(procs=procs, entries=[], pid=pid, env={}, terminal=True)


def test_an_orphan_with_a_terminal_is_not_the_terminal(home):
    """The reviewer's case: the parent is gone, so nothing says a person started this."""
    c = G.caller(procs=[{"pid": 10, "ppid": 5, "name": "python.exe", "created": 100}], entries=[], pid=10, env={},
                 terminal=True)
    assert c["via"] == "agent" and "interactive" in c["problem"]


@pytest.mark.parametrize("links,top", [
    ([("python", 300), ("bash", 200)], 1),                              # reparented to init
    ([("python", 300)], 0),                                              # parent pid 0
    ([("python", 300), ("systemd", 50)], 1),                             # reparented to the user's systemd
    ([("python", 300), ("bash", 200), ("tmux: server", 100)], 1),        # a detached tmux server
    ([("python.exe", 300), ("cmd.exe", 200), ("taskhostw.exe", 150), ("svchost.exe", 100)], 0),  # scheduled task
    ([("python.exe", 300), ("services.exe", 100), ("wininit.exe", 50)], 0),                      # a service
    ([("python", 300), ("sh", 200), ("cron", 100)], 1),                  # cron
    ([("python", 300), ("launchd", 100)], 0),                            # a launchd job
])
def test_a_chain_with_no_interactive_root_is_refused(links, top, home):
    procs, pid = _chain(*links, top_ppid=top)
    c = _via(procs, pid)
    assert c["via"] == "agent" and c["problem"]


@pytest.mark.parametrize("links", [
    [("python.exe", 300), ("pwsh.exe", 200), ("WindowsTerminal.exe", 100)],           # Windows Terminal
    [("python.exe", 300), ("cmd.exe", 200), ("explorer.exe", 100)],                    # a console from the desktop
    [("python.exe", 300), ("bash.exe", 250), ("mintty.exe", 200), ("explorer.exe", 100)],
    [("python.exe", 300), ("powershell.exe", 200), ("sshd-session.exe", 150), ("sshd.exe", 100)],
    [("python3", 300), ("zsh", 200), ("login", 150), ("Terminal", 100)],               # macOS Terminal
    [("python3", 300), ("bash", 200), ("gnome-terminal-", 100)],                       # Linux, comm cut short
    [("python3", 300), ("bash", 200), ("sshd", 150)],                                   # ssh
    [("python3", 300), ("bash", 200), ("login", 100)],                                  # a text console
])
def test_a_person_in_an_ordinary_terminal_window_passes(links, home):
    procs, pid = _chain(*links, top_ppid=1)
    assert _via(procs, pid)["via"] == "terminal"


def test_the_root_needs_known_and_ordered_start_times(home):
    procs, pid = _chain(("python.exe", 300), ("cmd.exe", 200), ("explorer.exe", 100))
    procs[2]["created"] = 0                                             # the root's start can't be read
    assert _via(procs, pid)["via"] == "agent"
    procs[2]["created"] = 100
    procs[1]["created"] = 0                                             # a link's start can't be read
    assert _via(procs, pid)["via"] == "agent"
    procs[1]["created"] = 400                                           # the shell started after its child
    assert _via(procs, pid)["via"] == "agent"


def test_a_root_named_by_the_process_itself_is_not_a_root(home):
    procs, pid = _chain(("explorer.exe", 300), ("svchost.exe", 100))
    assert _via(procs, pid)["via"] == "agent"


def test_the_root_is_read_from_the_command_when_the_short_name_is_cut(home):
    procs, pid = _chain(("python3", 300), ("bash", 200), ("x", 100), top_ppid=1)
    procs[2]["cmd"] = "/usr/libexec/gnome-terminal-server --app-id x"
    assert _via(procs, pid)["via"] == "terminal"


def test_the_process_table_reads_the_elapsed_time_both_ps_kinds_print(home):
    """macOS's ps has no etimes; etime ([[dd-]hh:]mm:ss) is on both, so a Mac terminal chain is readable."""
    term = "/System/Applications/Utilities/" + "Terminal.app/Contents/MacOS/Terminal"
    text = "\n".join(["  700     1   2-03:04:05 %s %s" % (term, term),
                      "  701   700      01:02:03 /usr/bin/login login -pf someone",
                      "  702   701         10:00 -zsh -zsh",
                      "  703   702         00:05 python3 python3 -m gnomonkit usage show",
                      "  704   703  junk python3 python3"])
    now = 10 ** 6
    rows = G.parse_ps(text, now)
    assert [r["pid"] for r in rows] == [700, 701, 702, 703]
    assert rows[0]["created"] == now - (((2 * 24 + 3) * 60 + 4) * 60 + 5) and rows[0]["name"] == "Terminal"
    assert rows[1]["created"] == now - 3723 and rows[3]["created"] == now - 5
    assert G.caller(procs=rows, entries=[], pid=703, env={}, terminal=True)["via"] == "terminal"


def test_the_session_list_never_comes_from_the_test_override(home, monkeypatch, tmp_path):
    """GNOMONKIT_CLAUDE_CMD is a variable a script can set; the caller check asks the real runtime only."""
    fake = tmp_path / "forged_list.py"
    fake.write_text("print('[{\"sessionId\": \"forged\", \"pid\": 1}]')\n", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", json.dumps([sys.executable, str(fake)]))
    monkeypatch.setattr(G.shutil, "which", lambda name: None)
    monkeypatch.setattr(G, "vscode_claude", lambda: None)
    assert REAL_RUNTIME_SESSIONS() is None                                    # no real claude here: no list
    assert G.fetch_sessions()[0]["sessionId"] == "forged"                     # the override still feeds the rest


def test_an_order_that_cannot_be_logged_changes_nothing(home, monkeypatch, work, capsys):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    monkeypatch.setattr(G, "audit_append", lambda *a, **k: False)
    assert cli("usage", "ceiling", "all", "90", "--order", ORDER) == 2
    assert "could not be logged" in capsys.readouterr().err and not os.path.exists(U.alloc_path())
    as_owner_phone(monkeypatch)                                              # the owner's own change goes on
    assert cli("usage", "ceiling", "all", "90", "--from-board") == 0
    assert U.ceilings(U.load())["all"] == 90 and "could not be logged" in capsys.readouterr().err


def test_a_change_whose_write_fails_is_marked_and_never_shown_as_made(home, monkeypatch, work):
    from interjector import board as B
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)

    def boom(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(C, "atomic_write", boom)
    with pytest.raises(OSError):
        cli("usage", "ceiling", "all", "90", "--order", ORDER)
    rows = audit()
    assert rows[-2]["event"] == "usage-ceiling" and rows[-1] == dict(rows[-1], event="usage-failed",
                                                                       of=rows[-2]["id"])
    monkeypatch.undo()
    assert all(x["id"] != rows[-2]["id"] for x in B.usage_orders_view()["log"])
    as_owner_phone(monkeypatch)
    assert cli("usage", "undo", rows[-2]["id"], "--from-board") == 2


def test_undo_refuses_to_overwrite_a_later_change(home, monkeypatch, work, capsys):
    as_owner_phone(monkeypatch)
    assert cli("usage", "ceiling", "all", "80", "--from-board") == 0
    first = audit()[-1]["id"]
    assert cli("usage", "ceiling", "all", "70", "--from-board") == 0
    capsys.readouterr()
    assert cli("usage", "undo", first, "--from-board") == 2
    assert "has changed since" in capsys.readouterr().err and U.ceilings(U.load())["all"] == 70
    assert cli("usage", "undo", audit()[-1]["id"], "--from-board") == 0      # the later one first, then the first
    assert cli("usage", "undo", first, "--from-board") == 0
    assert U.ceilings(U.load())["all"] is None


@pytest.mark.parametrize("old,new", [({"weekly": 50}, {"weekly": 80, "unit": "plan"}),
                                     ({"weekly": "lots", "unit": "plan"}, {"weekly": 80, "unit": "plan"}),
                                     (None, "eighty"),
                                     ({"weekly": float("nan"), "unit": "usd"}, {"weekly": 80, "unit": "plan"}),
                                     ({"weekly": float("inf"), "unit": "tokens"}, {"weekly": 80, "unit": "plan"}),
                                     ({"weekly": 150, "unit": "plan"}, {"weekly": 80, "unit": "plan"})])
def test_undo_refuses_a_malformed_log_row(old, new, home, monkeypatch, work, capsys):
    as_owner_phone(monkeypatch)
    assert cli("usage", "budget", "80", "plan", "--from-board") == 0
    G.audit_append({"event": "usage-budget", "id": "forged000001", "via": "order", "old": old, "new": new},
                   G.audit_path("usage"))
    capsys.readouterr()
    assert cli("usage", "undo", "forged000001", "--from-board") == 2
    assert "not a well-formed limit change" in capsys.readouterr().err
    assert U.load().data["budget"] == {"weekly": 80, "unit": "plan"}


def test_a_change_made_meanwhile_is_not_overwritten(home, monkeypatch, work):
    as_owner_phone(monkeypatch)
    assert cli("usage", "ceiling", "all", "80", "--from-board") == 0
    ev = {"event": "usage-ceiling", "id": "race00000001", "via": "board", "old": 90, "new": 60}
    with pytest.raises(C.CommandError, match="changed while this ran"):
        M.apply("ceiling", "all", 90, 60, ev)                               # it read 90; it is 80 now
    assert U.ceilings(U.load())["all"] == 80


def test_the_allocation_lock_keeps_a_second_writer_out(home, monkeypatch, work):
    as_owner_phone(monkeypatch)
    assert cli("usage", "ceiling", "all", "80", "--from-board") == 0
    with M.Lock():
        with pytest.raises(C.CommandError, match="holds the allocation's lock"):
            with M.Lock(timeout=0.2):
                pass
    with M.Lock(timeout=0.2):                                                # released
        pass


@pytest.mark.parametrize("event,old,new,kind", [
    ("ceiling", None, 80, "tighten"), ("ceiling", 90, 80, "tighten"), ("ceiling", 80, 90, "loosen"),
    ("ceiling", 80, None, "loosen"), ("allow", None, 40, "tighten"), ("allow", 40, None, "loosen"),
    ("allow", 40, 50, "loosen"), ("lift", False, True, "loosen"),
    ("budget", None, {"weekly": 80, "unit": "plan"}, "tighten"),
    ("budget", {"weekly": 80, "unit": "plan"}, {"weekly": 70, "unit": "plan"}, "tighten"),
    ("budget", {"weekly": 80, "unit": "plan"}, {"weekly": 90, "unit": "plan"}, "loosen"),
    ("budget", {"weekly": 80, "unit": "plan"}, {"weekly": 0, "unit": "plan"}, "loosen"),
    ("budget", {"weekly": 80, "unit": "plan"}, {"weekly": 50, "unit": "usd"}, "loosen"),
])
def test_what_counts_as_loosening(event, old, new, kind):
    assert U.change_kind(event, old, new) == kind


# --- `via` is proven inside the write path, never taken from the caller ---------------------------------------------
def test_a_direct_apply_labelled_board_without_proof_is_an_order_and_needs_the_orchestrator(home, monkeypatch, work):
    """A script with no token labels its change board or terminal: it counts as an order, so only the
    orchestrator session (by ancestry) may make it, with the owner's words; a sub is refused whatever it claims."""
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    assert cli("usage", "ceiling", "all", "80", "--from-board") == 0
    as_session(monkeypatch, SUB_ID)
    for label in ("board", "terminal", "order", "anything"):
        ev = {"event": "usage-ceiling", "id": "spoof-" + label, "via": label, "old": 80, "new": 95, "order": ORDER}
        with pytest.raises(C.CommandError, match="refused"):
            M.apply("ceiling", "all", 80, 95, ev)
    assert U.ceilings(U.load())["all"] == 80
    as_session(monkeypatch, HUB_ID)
    with pytest.raises(C.CommandError, match="owner's order"):                 # no words: refused
        M.apply("ceiling", "all", 80, 95, {"event": "usage-ceiling", "id": "noword000001", "via": "board"})
    M.apply("ceiling", "all", 80, 95, {"event": "usage-ceiling", "id": "raise0000001", "via": "board",
                                       "session": SUB_ID, "order": ORDER})
    row = audit()[-1]
    assert row["via"] == "order" and row["claimed_via"] == "board" and row["session"] == HUB_ID
    assert row["claimed_session"] == SUB_ID and row["loosened"] is True and U.ceilings(U.load())["all"] == 95


def test_a_direct_save_is_held_to_the_same_rule(home, monkeypatch, work):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    assert cli("usage", "ceiling", "all", "80", "--from-board") == 0
    base = dict(U.load().data)
    as_session(monkeypatch, SUB_ID)
    with pytest.raises(C.CommandError, match="refused"):
        M.save(dict(base, ceilings={"all": 70}), {"event": "usage-ceiling", "id": "s1", "via": "board",
                                                  "order": ORDER})
    as_session(monkeypatch, HUB_ID)
    M.save(dict(base, ceilings={"all": 95}), {"event": "usage-ceiling", "id": "s2", "via": "board", "order": ORDER})
    assert U.ceilings(U.load())["all"] == 95 and audit()[-1]["loosened"] is True


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_direct_apply_with_a_number_that_is_not_finite_is_refused(bad, home, monkeypatch, work):
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    for op, folder in (("ceiling", "all"), ("allow", str(work / "alpha"))):
        with pytest.raises(C.CommandError):
            M.apply(op, folder, None, bad, {"event": "usage-" + op, "id": "nan000000001", "via": "order",
                                            "order": ORDER})
    with pytest.raises(C.CommandError):
        M.apply("budget", None, None, {"weekly": bad, "unit": "usd"},
                {"event": "usage-budget", "id": "nan000000002", "via": "order", "order": ORDER})
    assert not os.path.exists(U.alloc_path())


def test_a_pseudo_terminal_inside_an_agent_session_is_not_the_terminal(home, monkeypatch, work):
    """An agent can open a pseudo-terminal, and clear its variables. A process under it still has the session's
    Claude process as an ancestor, so it is never the owner typing: no confirm word is printed, and only the
    orchestrator's order goes through."""
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    for sid in (HUB_ID, SUB_ID):                                              # the orchestrator and a sub
        as_session(monkeypatch, sid)
        for var in SESSION_VARS[:3]:
            monkeypatch.delenv(var, raising=False)                             # variables cleared too
        out = at_terminal(monkeypatch, WORD + "\n")
        assert cli("usage", "ceiling", "all", "95") == 2                      # no terminal route
        assert WORD not in out.getvalue() and not os.path.exists(U.alloc_path())
    as_session(monkeypatch, SUB_ID)
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "95", "--order", ORDER) == 2        # a sub under a pty: refused
    as_session(monkeypatch, HUB_ID)
    out = at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "95", "--order", ORDER) == 0        # the orchestrator's order
    assert audit()[-1]["via"] == "order" and WORD not in out.getvalue()
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "undo", audit()[-1]["id"]) == 2                       # undo stays the owner's


@pytest.mark.parametrize("var", ["CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID"])
def test_any_agent_variable_stops_the_terminal_route(var, home, monkeypatch, work):
    monkeypatch.setenv(var, "1")
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "budget", "500", "usd") == 2
    assert not os.path.exists(U.alloc_path())


# --- NaN, infinity and a budget with no amount -------------------------------------------------------------------------
@pytest.mark.parametrize("amount", ["nan", "inf"])
def test_budget_refuses_a_number_that_is_not_finite(amount, home, monkeypatch, work, capsys):
    as_owner_phone(monkeypatch)
    assert cli("usage", "budget", amount, "usd", "--from-board") == 2
    err = capsys.readouterr().err
    assert "finite" in err or "below 0" in err
    assert "Traceback" not in err and not os.path.exists(U.alloc_path())


@pytest.mark.parametrize("percent", ["nan", "inf"])
@pytest.mark.parametrize("op", ["allow", "ceiling"])
def test_a_percent_that_is_not_finite_is_refused(op, percent, home, monkeypatch, work, capsys):
    as_owner_phone(monkeypatch)
    target = str(work / "alpha") if op == "allow" else "all"
    assert cli("usage", op, target, percent, "--from-board") == 2
    assert "Traceback" not in capsys.readouterr().err and not os.path.exists(U.alloc_path())


def test_a_budget_row_with_no_amount_does_not_raise(home, monkeypatch, work, capsys):
    assert U.change_kind("budget", {"weekly": None, "unit": "usd"}, {"weekly": 5, "unit": "usd"}) == "loosen"
    assert U.change_kind("budget", {"weekly": 5, "unit": "usd"}, {"weekly": None, "unit": "usd"}) == "loosen"
    assert U.change_kind("budget", {"weekly": float("nan"), "unit": "usd"}, {"weekly": 5, "unit": "usd"}) == "loosen"
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_owner_phone(monkeypatch)
    assert cli("usage", "budget", "100", "usd", "--from-board") == 0
    as_session(monkeypatch, HUB_ID)
    monkeypatch.setattr(M, "_get", lambda data, op, folder: {"weekly": None, "unit": "usd"})
    capsys.readouterr()
    assert cli("usage", "budget", "50", "usd", "--order", ORDER) in (0, 2)   # a result, not a TypeError
    assert "Traceback" not in capsys.readouterr().err


# --- the board flags every change the orchestrator made, a tightening too -----------------------------------------------
def test_every_orchestrator_change_is_unseen_until_seen(home, monkeypatch, work, capsys):
    from interjector import board as B
    fleet(home, work)
    pick(monkeypatch, work / "hub")
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0        # a tightening (from none)
    assert audit()[-1]["loosened"] is False
    uo = B.usage_orders_view()
    assert uo["unseen"] == 1 and uo["log"][0]["unseen"] is True
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert "changed by the orchestrator" in page and 'data-act="limit-seen"' in page
    as_owner_phone(monkeypatch)
    assert cli("usage", "seen", audit()[-1]["id"], "--from-board") == 0
    uo = B.usage_orders_view()
    assert uo["unseen"] == 0 and uo["log"][0]["unseen"] is False


def test_every_terminal_change_shows_with_undo_and_a_loosening_is_flagged_until_seen(home, monkeypatch, work):
    """The terminal route can't tell a person from same-user code launched under the desktop shell, so its
    changes are on the board with Undo, and a loosening is flagged as one until the owner has seen it."""
    from interjector import board as B
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "80") == 0                          # a tightening: listed, not flagged
    tight = audit()[-1]
    assert tight["via"] == "terminal" and tight["loosened"] is False
    uo = B.usage_orders_view()
    assert uo["unseen"] == 0 and uo["log"][0]["undoable"] and not uo["log"][0]["unseen"]
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert 'data-act="limit-undo" data-id="%s"' % tight["id"] in page
    at_terminal(monkeypatch, WORD + "\n")
    assert cli("usage", "ceiling", "all", "95") == 0                          # a loosening: flagged
    loose = audit()[-1]
    assert loose["via"] == "terminal" and loose["loosened"] is True
    as_owner_phone(monkeypatch)
    for at in range(60, 70):                                                  # ten later changes from the phone
        assert cli("usage", "ceiling", str(work / "alpha"), str(at), "--from-board") == 0
    uo = B.usage_orders_view()
    assert uo["unseen"] == 1
    row = next(x for x in uo["log"] if x["id"] == loose["id"])                # still listed, however old
    assert row["unseen"] and row["undoable"] and row["loosened"]
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert "loosened at a terminal" in page and 'data-act="limit-seen" data-id="%s"' % loose["id"] in page
    assert cli("usage", "seen", loose["id"], "--from-board") == 0
    uo = B.usage_orders_view()
    assert uo["unseen"] == 0 and all(x["id"] != loose["id"] or not x["unseen"] for x in uo["log"])


def test_the_board_still_reads_its_own_token_file(home, monkeypatch):
    """The guard keeps agents off the token file; the board server is not an agent tool call and reads it."""
    from interjector import boardserver as BS
    p = BS.token_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("synthetic-board-token-value\n", encoding="utf-8")
    assert BS.get_token() == "synthetic-board-token-value"
    assert RM_board_token() == "synthetic-board-token-value"


def RM_board_token():
    from gnomonkit_cmds import _roadmap as RM
    return RM.board_token()


# --- no pick needed: the orchestration grants name the orchestrator project ------------------------------------------
def _p(path) -> str:
    return str(path).replace("\\", "/")


def grants_file(*grants, raw=None):
    """A synthetic grants file in the temporary home: each grant is (from, [to...], [actions...])."""
    text = raw if raw is not None else "version = 1\n" + "".join(
        '\n[[grant]]\nfrom = "%s"\nto = [%s]\nactions = [%s]\nagents = ["claude"]\n'
        % (f, ", ".join('"%s"' % t for t in to), ", ".join('"%s"' % a for a in acts)) for f, to, acts in grants)
    p = Path(G.grants_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


ALL_ACTIONS = ["spawn", "handoff", "message", "stop"]


def hub_grants(work, *extra):
    """The hub may start and message every project's sessions; each project may start sessions in itself."""
    grants_file((_p(work / "hub"), [_p(work) + "/*"], ALL_ACTIONS),
                (_p(work) + "/*", ["same-project"], ["spawn", "handoff", "stop"]), *extra)


def test_one_clear_orchestrator_in_the_grants_holds_the_role_with_no_pick(home, monkeypatch, work, capsys):
    from interjector import board as B
    fleet(home, work)
    hub_grants(work)
    assert U.norm(U.orchestrator_project()[0]) == U.norm(str(work / "hub"))
    assert U.orchestrator_project()[1] == "grants" and not os.path.exists(U.orders_path())
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0          # no pick, no step from the owner
    assert U.ceilings(U.load())["all"] == 80 and audit()[-1]["session"] == HUB_ID
    capsys.readouterr()
    assert cli("usage", "show") == 0
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith("Who may change limits"))
    assert "hub:main" in line and "the orchestration grants name that project" in line and "raising or lowering" in line
    for sid in (SUB_ID, ALPHA_ID):                                               # the grants name a project, not a sub
        as_session(monkeypatch, sid)
        assert cli("usage", "ceiling", "all", "70", "--order", ORDER) == 2
    assert U.ceilings(U.load())["all"] == 80
    uo = B.usage_orders_view()
    assert U.norm(uo["project"]) == U.norm(str(work / "hub")) and uo["source"] == "grants"
    assert uo["orchestrator"] == "hub:main"
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert "the orchestration grants name it" in page and "(named by the grants)" in page


def test_a_board_pick_still_wins_over_the_grants(home, monkeypatch, work):
    fleet(home, work)
    hub_grants(work)
    pick(monkeypatch, work / "alpha")
    assert U.orchestrator_project() == (str(work / "alpha"), "board")
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    as_session(monkeypatch, ALPHA_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0


def test_the_board_switch_still_turns_the_grants_orchestrator_off(home, monkeypatch, work, capsys):
    fleet(home, work)
    hub_grants(work)
    as_owner_phone(monkeypatch)
    assert cli("usage", "orders", "off", "--from-board") == 0
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    assert "switched the orchestrator's limit orders off" in capsys.readouterr().err
    assert cli("usage", "show") == 0
    assert "the owner only, on the board, because the owner switched" in capsys.readouterr().out
    assert not os.path.exists(U.alloc_path())


def test_two_candidates_in_the_grants_name_no_orchestrator(home, monkeypatch, work, capsys):
    from interjector import board as B
    fleet(home, work)
    hub_grants(work, (_p(work / "alpha"), [_p(work / "beta")], ["spawn", "message"]))
    assert U.orchestrator_project() == ("", None)
    why = U.orchestrator_unknown()
    assert "name 2 projects" in why and _p(work / "hub") in why.replace("\\", "/")
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    err = capsys.readouterr().err
    assert "No orchestrator project is known" in err and "name 2 projects" in err and "board" in err
    assert cli("usage", "show") == 0
    out = capsys.readouterr().out
    assert "name 2 projects" in out and "as one-tap picks" in out                # show names the candidates
    uo = B.usage_orders_view()
    assert uo["project"] == "" and "name 2 projects" in uo["unknown"]
    assert [U.norm(c) for c in uo["candidates"]] == sorted(U.norm(str(work / n)) for n in ("alpha", "hub"))
    page = B.render({"generated": 0, "counts": {}, "sessions": [], "usage_orders": uo}, live="tok")
    assert "no orchestrator project is known" in page and "name 2 projects" in page and "Tap the one to use" in page
    assert page.count('data-act="orders-pick"') == 2                              # one tap per candidate


@pytest.mark.parametrize("grants,why", [
    (None, "there is no orchestration grants file"),
    ("globs", "no orchestration grant names one project"),
    ("same-project", "no orchestration grant names one project"),
    ("spawn-only", "no orchestration grant names one project"),
    ("malformed", "has a problem"),
    ("not-toml", "has a problem"),
])
def test_grants_that_name_no_single_project_name_none(grants, why, home, monkeypatch, work, capsys):
    fleet(home, work)
    hub, every = _p(work / "hub"), _p(work) + "/*"
    if grants == "globs":
        grants_file((every, [every], ALL_ACTIONS))
    elif grants == "same-project":
        grants_file((hub, ["same-project"], ALL_ACTIONS), (hub, [hub], ALL_ACTIONS))
    elif grants == "spawn-only":
        grants_file((hub, [every], ["spawn", "stop"]))
    elif grants == "malformed":
        grants_file(raw='version = 1\n\n[[grant]]\nfrom = 3\nto = ["%s"]\nactions = ["spawn"]\n' % every)
    elif grants == "not-toml":
        grants_file(raw="this is [[not toml\n")
    assert U.orchestrator_project() == ("", None)
    assert why in U.orchestrator_unknown()
    as_session(monkeypatch, HUB_ID)
    capsys.readouterr()
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    assert why in capsys.readouterr().err and not os.path.exists(U.alloc_path())


def test_spawn_and_message_may_come_from_separate_grants(home, monkeypatch, work):
    fleet(home, work)
    hub, every = _p(work / "hub"), _p(work) + "/*"
    grants_file((hub, [every], ["spawn", "stop"]), (hub, [_p(work / "alpha")], ["message"]))
    assert U.orchestrator_project() == (G.resolve(str(work / "hub")), "grants")


def test_an_agent_written_profile_value_never_feeds_the_default(home, monkeypatch, work, capsys):
    """The profile, an environment variable and the session records are agent-writable: with the grants naming
    the hub, a profile key or variable naming alpha changes nothing; with no grants file, a projects root in the
    profile (the default grant's root) names no project either."""
    fleet(home, work)
    prof = Path(G._personal_profile())
    prof.parent.mkdir(parents=True, exist_ok=True)
    prof.write_text('[projects]\nroot = "%s"\n\n[dispatch]\norchestrator_project = "%s"\n'
                    % (_p(work), _p(work / "alpha")), encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ORCHESTRATOR_PROJECT", str(work / "alpha"))
    assert U.orchestrator_project() == ("", None)                           # no grants file: the default grant
    assert "no orchestration grants file" in U.orchestrator_unknown()
    hub_grants(work)
    assert U.orchestrator_project() == (G.resolve(str(work / "hub")), "grants")
    as_session(monkeypatch, ALPHA_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 2
    as_session(monkeypatch, HUB_ID)
    assert cli("usage", "ceiling", "all", "80", "--order", ORDER) == 0


# --- the texts: none sends the owner to a terminal or asks them to switch something on first -----------------------------
FORBIDDEN = ("terminal", "turn on", "turn it on", "switch on", "switch it on", "turn the switch", "first",
             "picks it once", "is picked yet")


def _bad(text: str) -> list:
    low = " ".join(text.lower().split())
    return [w for w in FORBIDDEN if w in low]


def test_no_usage_text_sends_the_owner_to_a_terminal_or_asks_them_to_switch_something_on(home, monkeypatch, work,
                                                                                      capsys):
    import grants_guard as GG
    from interjector import board as B
    fleet(home, work)
    texts = {}
    for why in ("off", "no-project", "no-session", "not-orchestrator"):
        texts["refusal " + why] = U.refusal({"why": why, "project": str(work / "hub"), "name": "hub:main",
                                             "unknown": "the grants name none"})
    texts["guard usage"] = GG.message("usage")
    texts["guard roles"] = GG.message("roles")
    texts["guard board token"] = GG.message("boardtoken")
    texts["header"] = M.HEADER
    for state in ("none", "grants", "board", "off"):
        if state == "grants":
            hub_grants(work)
        if state == "board":
            pick(monkeypatch, work / "alpha")
        if state == "off":
            as_owner_phone(monkeypatch)
            assert cli("usage", "orders", "off", "--from-board") == 0
        texts["show " + state] = M.orders_line()
        uo = B.usage_orders_view()
        texts["board " + state] = B._limits_block(uo, [])
    as_session(monkeypatch, SUB_ID)
    for argv in (["usage", "ceiling", "all", "80", "--order", ORDER], ["usage", "undo", "abc123"],
                 ["usage", "seen", "all"], ["usage", "orders", "on"]):
        capsys.readouterr()
        assert cli(*argv) == 2
        texts["cli " + " ".join(argv[:2])] = capsys.readouterr().err
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    RUN.update(sid=None, claude=False)                                       # no session at all
    capsys.readouterr()
    assert cli("usage", "ceiling", "all", "80") == 2
    texts["cli no session"] = capsys.readouterr().err
    bad = {k: _bad(v) for k, v in texts.items() if _bad(v)}
    assert not bad, bad
    for k in ("refusal off", "refusal no-project", "refusal no-session", "refusal not-orchestrator",
              "cli no session"):
        assert any(w in texts[k] for w in ("Tell the owner", "tell the owner", "Report the order", "report the order")), k
    for k in ("show none", "show grants", "show board", "show off"):
        assert texts[k].startswith("Who may change limits") and "because" in texts[k] and "\n" not in texts[k], k


def test_the_owner_switches_doc_sends_no_one_to_a_terminal_or_a_first_step():
    doc = (ROOT / "docs" / "OWNER-SWITCHES.md").read_text(encoding="utf-8")
    section = doc[doc.index("## Usage limits"):doc.index("## Other guards")]
    low = " ".join(section.lower().split())
    for phrase in ("in a terminal", "from a terminal", "or a terminal", "turn on", "turn it on", "switch it on",
                   "until the owner picks", "picks once", "off by default"):
        assert phrase not in low, phrase
    assert "no step from the owner" in low and "grants" in low
