"""Item 536: every role-based command asks gk_grants.who() (process ancestry checked against the runtime's
session list), never an environment variable or a flag.

In-process, with a synthetic process table, a synthetic session list and a temporary home. For each command
that changed: the owner at a terminal, the orchestrator, another primary, a sub, an in-session subagent (the
same ancestry as its session), and a caller whose session id is cleared or forged. One real child process
with no shim and a forged session id must be refused too.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
DISPATCH = IJ / "skills" / "session-dispatch" / "dispatch.py"
for p in (str(CORE), str(CORE / "hooks"), str(IJ), str(IJ / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_grants as G  # noqa: E402

pytestmark = pytest.mark.real_caller

CLAUDE_PROC, SHELL_PROC, SUBAGENT_PROC = 990001, 990002, 990003
ORCH, PRIM, SUB, SUB2 = "orch-0001", "prim-0002", "sub-0003", "sub-0004"


def _load_dispatch():
    spec = importlib.util.spec_from_file_location("dispatch_under_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


D = _load_dispatch()
R = D.R


class Net:
    """Which session this test process runs in."""
    session = ORCH
    claude = True


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Four sessions (orchestrator, another primary, a sub of the orchestrator, a sub of the other primary),
    projects on disk, and the process table showing this process under the session in Net.session."""
    home = tmp_path / "home" / ".gnomonkit"
    (home / "dispatch").mkdir(parents=True)
    hub, other = tmp_path / "hub", tmp_path / "other"
    hub.mkdir()
    other.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    for v in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "GNOMONKIT_BOARD_ACTION"):
        monkeypatch.delenv(v, raising=False)
    store = {
        ORCH: {"name": "hub:main", "role": "primary", "project": str(hub), "sessionId": ORCH},
        PRIM: {"name": "other:main", "role": "primary", "project": str(other), "sessionId": PRIM},
        SUB: {"name": "sub:hub/job", "role": "sub", "project": str(hub), "sessionId": SUB, "parent_id": ORCH},
        SUB2: {"name": "sub:other/job", "role": "sub", "project": str(other), "sessionId": SUB2, "parent_id": PRIM},
    }
    (home / "dispatch" / "roles.json").write_text(json.dumps(store), encoding="utf-8")
    pids = {ORCH: CLAUDE_PROC, PRIM: CLAUDE_PROC + 10, SUB: CLAUDE_PROC + 20, SUB2: CLAUDE_PROC + 30}
    folders = {ORCH: hub, PRIM: other, SUB: hub, SUB2: other}
    entries = [{"sessionId": s, "id": s, "name": store[s]["name"], "pid": pids[s], "cwd": str(folders[s]),
                "kind": "background", "state": "running"} for s in store]

    def table():
        rows = [{"pid": os.getpid(), "ppid": SHELL_PROC, "name": "python.exe", "created": 300, "exe": "x"},
                {"pid": SHELL_PROC, "ppid": pids.get(Net.session, 5000), "name": "bash.exe", "created": 200,
                 "exe": "x"},
                {"pid": 5000, "ppid": 4, "name": "explorer.exe", "created": 100, "exe": "x"}]
        for s, pid in pids.items():
            rows.append({"pid": pid, "ppid": 1, "name": "claude.exe" if Net.claude else "explorer.exe",
                         "created": 100, "exe": "x"})
        return rows

    Net.session, Net.claude = ORCH, True
    monkeypatch.setattr(G, "process_table", table)
    monkeypatch.setattr(G, "runtime_sessions", lambda *a: entries)
    monkeypatch.setattr(G, "_system_exe", lambda exe, windows=None: bool(exe))
    monkeypatch.setattr(G, "at_terminal", lambda stdin=None, stdout=None: False)
    # the order file: the owner picked the hub project on the board
    (home / "usage-orders.json").write_text(json.dumps({"on": True, "project": str(hub)}), encoding="utf-8")
    G.forget_caller()
    return {"entries": entries, "hub": hub, "other": other, "home": home}


def as_session(monkeypatch, session, env_session=None):
    """Run "as" `session`: the process table puts this process under it; the environment says `env_session`
    (default the same, since a real session's variables match its ancestry)."""
    Net.session = session
    G.forget_caller()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", env_session if env_session is not None else session)


def at_owner_terminal(monkeypatch):
    Net.claude = False
    Net.session = None
    monkeypatch.setattr(G, "at_terminal", lambda stdin=None, stdout=None: True)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    G.forget_caller()


def refused(fn, *a, **k):
    with pytest.raises(D.Refused) as e:
        fn(*a, **k)
    return str(e.value)


# ---- who the caller is --------------------------------------------------------------------------------------
def test_the_caller_is_the_session_ancestry_names_whatever_the_environment_says(world, monkeypatch):
    as_session(monkeypatch, SUB, env_session=ORCH)                   # a sub forging the orchestrator's id
    c = G.who()
    assert c["session"] == "" and c["problem"] and c["via"] == "agent"
    assert D.caller_kind(world["entries"]) == "sub"                  # an agent that can't be told is a sub
    as_session(monkeypatch, SUB)
    assert G.who()["session"] == SUB and D.caller_kind(world["entries"]) == "sub"


def test_a_cleared_session_id_changes_nothing(world, monkeypatch):
    as_session(monkeypatch, SUB)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    G.forget_caller()
    assert G.who()["session"] == SUB
    assert D.caller_kind(world["entries"]) == "sub"                  # not "owner": no terminal, a Claude ancestor


def test_the_orchestrator_and_another_primary_and_the_owner(world, monkeypatch):
    as_session(monkeypatch, ORCH)
    assert D.caller_kind(world["entries"]) == "orchestrator"
    as_session(monkeypatch, PRIM)
    assert D.caller_kind(world["entries"]) == "primary"
    at_owner_terminal(monkeypatch)
    assert D.caller_kind(world["entries"]) == "owner" and G.who()["via"] == "terminal"


def test_an_in_session_subagent_is_its_session(world, monkeypatch):
    as_session(monkeypatch, SUB)
    base = G.process_table

    def deeper():
        rows = base()
        for r in rows:
            if r["pid"] == os.getpid():
                r["ppid"] = SUBAGENT_PROC
        rows.append({"pid": SUBAGENT_PROC, "ppid": SHELL_PROC, "name": "node.exe", "created": 250, "exe": "x"})
        return rows
    monkeypatch.setattr(G, "process_table", deeper)
    G.forget_caller()
    assert G.who()["session"] == SUB and D.caller_kind(world["entries"]) == "sub"


def test_the_orchestrator_does_not_come_from_a_command_override(world, monkeypatch, tmp_path):
    """GNOMONKIT_CLAUDE_CMD is a variable a script can set; the role lookup never asks it."""
    fake = tmp_path / "forged.py"
    fake.write_text("import json\nprint(json.dumps([{'sessionId': 'sub-0003', 'id': 'sub-0003', 'pid': 1}]))\n",
                    encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", json.dumps([sys.executable, str(fake)]))
    as_session(monkeypatch, SUB)
    assert not G.holds_orchestrator(SUB, R.load(), world["entries"])
    assert G.holds_orchestrator(ORCH, R.load(), world["entries"])


# ---- --session on done and label --------------------------------------------------------------------------
def test_session_flag_belongs_to_self_parent_or_the_orchestrator(world, monkeypatch):
    e = world["entries"]
    as_session(monkeypatch, SUB)
    D.check_target_session(e, SUB)                                    # itself
    assert "--session" in refused(D.check_target_session, e, SUB2)    # another sub
    assert "--session" in refused(D.check_target_session, e, ORCH)    # the orchestrator
    as_session(monkeypatch, ORCH)
    D.check_target_session(e, SUB)                                    # its own sub
    D.check_target_session(e, SUB2)                                   # the orchestrator acts on any session
    as_session(monkeypatch, PRIM)
    D.check_target_session(e, SUB2)                                   # its own sub
    assert "--session" in refused(D.check_target_session, e, SUB)     # another project's sub: not "any primary"
    at_owner_terminal(monkeypatch)
    D.check_target_session(e, SUB)                                    # the owner at a terminal
    as_session(monkeypatch, SUB, env_session=ORCH)                    # forged id
    assert "--session" in refused(D.check_target_session, e, SUB2)


# ---- stop and close ---------------------------------------------------------------------------------------
def test_who_may_stop_whom(world, monkeypatch):
    e = world["entries"]
    as_session(monkeypatch, SUB)
    assert D.may_act_on(e, SUB)
    assert not D.may_act_on(e, SUB2) and not D.may_act_on(e, PRIM) and not D.may_act_on(e, ORCH)
    as_session(monkeypatch, ORCH)
    assert D.may_act_on(e, SUB2) and D.may_act_on(e, PRIM)
    as_session(monkeypatch, PRIM)
    assert D.may_act_on(e, SUB2) and not D.may_act_on(e, SUB)
    assert not D.may_act_on(e, SUB, own_project_primary=True)         # another project's sub
    as_session(monkeypatch, ORCH)
    D_sub_of_hub = D.may_act_on(e, SUB, own_project_primary=True)
    assert D_sub_of_hub
    at_owner_terminal(monkeypatch)
    assert D.may_act_on(e, PRIM)
    as_session(monkeypatch, SUB, env_session=ORCH)
    assert not D.may_act_on(e, PRIM)


# ---- the guard names -------------------------------------------------------------------------------------
def test_real_subprocess_with_a_forged_session_id_is_refused(world, tmp_path):
    """No shim, no patches: a child that claims the orchestrator's session id with no Claude ancestor is no
    owner and no orchestrator."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GKTEST") and k != "PYTHONPATH"}
    env.update(CLAUDE_CODE_SESSION_ID=ORCH, CLAUDECODE="1", GNOMONKIT_HOME=str(world["home"]))
    code = ("import sys, json; sys.path.insert(0, %r); import gk_grants as G; c = G.who(); "
            "print(json.dumps({'via': c['via'], 'session': c['session'], 'owner': G.is_owner(c)}))"
            % str(CORE / "hooks"))
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got["via"] == "agent" and got["session"] == "" and got["owner"] is False


# ---- the location rule for a terminal's root --------------------------------------------------------------
def test_a_root_must_sit_where_the_system_keeps_programs(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "_BASES", ["C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)"])
    assert G._system_exe("C:\\Windows\\explorer.exe", windows=True)
    assert G._system_exe("C:\\Program Files\\WindowsApps\\x\\wt.exe", windows=True)
    assert not G._system_exe("D:\\scratch\\bin\\explorer.exe", windows=True)
    assert not G._system_exe("", windows=True) and not G._system_exe("explorer.exe", windows=True)
    # a per-user install (an editor, Git Bash under the local app data folder) is a place a session can write:
    per_user = "C:\\" + "Us" + "ers\\someone\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe"
    assert not G._system_exe(per_user, windows=True)


def test_the_system_folders_never_come_from_the_callers_environment(monkeypatch, tmp_path):
    """The names the old rule read from the environment are pointed at a writable folder: still refused."""
    mine = tmp_path / "bin"
    mine.mkdir()
    monkeypatch.setattr(G, "_BASES", None)                      # worked out afresh, not cached from another test
    for v in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "windir"):
        monkeypatch.setenv(v, str(mine))
    fake = str(mine / "explorer.exe")
    assert not G._system_exe(fake, windows=True)
    assert str(mine).lower() not in [b.lower() for b in G._windows_bases()]
    if os.name == "nt":
        assert G._system_exe(os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "Windows", "explorer.exe"), windows=True)



_PF = "C:\\Program Files\\"
_PER_USER = "C:\\" + "Us" + "ers\\someone\\AppData\\Local\\Programs\\"
# (host, the root's name, where its program file sits, accepted as a terminal root)
HOSTS = [
    ("Windows Terminal", "WindowsTerminal.exe",
     _PF + "WindowsApps\\Microsoft.WindowsTerminal_1.0_x64__x\\WindowsTerminal.exe", True),
    ("classic console host (cmd or PowerShell from the desktop shell)", "explorer.exe",
     "C:\\Windows\\explorer.exe", True),
    ("machine-wide VS Code", "Code.exe", _PF + "Microsoft VS Code\\Code.exe", True),
    ("machine-wide Git Bash", "mintty.exe", _PF + "Git\\usr\\bin\\mintty.exe", True),
    ("per-user VS Code", "Code.exe", _PER_USER + "Microsoft VS Code\\Code.exe", False),
    ("per-user Git Bash", "mintty.exe", _PER_USER + "Git\\usr\\bin\\mintty.exe", False),
    ("a copy of explorer in a writable folder", "explorer.exe", "D:\\scratch\\explorer.exe", False),
]


@pytest.mark.parametrize("host,name,exe,accepted", HOSTS, ids=[h[0] for h in HOSTS])
def test_terminal_hosts_accepted_and_refused(host, name, exe, accepted, monkeypatch):
    """A faked process table: python under a shell (cmd, PowerShell) under the host. A real owner terminal is
    accepted wherever the system or an installer keeps the program; a per-user install is refused."""
    real = G._system_exe
    monkeypatch.setattr(G, "_BASES", ["C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)"])
    monkeypatch.setattr(G, "_system_exe", lambda e, windows=None: real(e, windows=True))
    for shell in ("cmd.exe", "powershell.exe", "pwsh.exe"):
        chain = [{"pid": 4, "ppid": 3, "name": "python.exe", "created": 40, "exe": "x"},
                 {"pid": 3, "ppid": 2, "name": shell, "created": 30, "exe": _PF + "PowerShell\\7\\" + shell},
                 {"pid": 2, "ppid": 5, "name": name, "created": 20, "exe": exe},
                 {"pid": 5, "ppid": 6, "name": "launcher.exe", "created": 10, "exe": "x"}]
        got = G.interactive_root(chain)
        assert (got is not None and got["pid"] == 2) is accepted, host


def test_a_same_named_program_in_a_writable_place_is_no_terminal_root(monkeypatch):
    monkeypatch.setattr(G, "_system_exe", lambda exe, windows=None: str(exe).startswith("/usr/"))
    chain = [{"pid": 3, "ppid": 2, "name": "python", "created": 30, "exe": "/usr/bin/python"},
             {"pid": 2, "ppid": 1, "name": "xterm", "created": 20, "exe": "/home/u/bin/xterm"}]
    assert G.interactive_root(chain + [{"pid": 1, "ppid": 0, "name": "init", "created": 1}]) is None
    chain[1]["exe"] = "/usr/bin/xterm"
    assert G.interactive_root(chain)["pid"] == 2


@pytest.mark.parametrize("root", ["mosh-server", "dropbear", "code", "cursor", "konsole", "wezterm-gui.exe"])
def test_more_interactive_roots_are_known(root, monkeypatch):
    monkeypatch.setattr(G, "_system_exe", lambda exe, windows=None: True)
    chain = [{"pid": 3, "ppid": 2, "name": "python", "created": 30, "exe": "x"},
             {"pid": 2, "ppid": 1, "name": root, "created": 20, "exe": "x"}]
    assert G.interactive_root(chain)["pid"] == 2


# ---- starting, sweeping, lessons, the cap, the board token -------------------------------------------------
def test_only_an_owner_primary_or_orchestrator_starts_a_primary(world, monkeypatch):
    e = world["entries"]
    as_session(monkeypatch, SUB)
    assert "starts subs only" in refused(D.require_may_start, e, D.R.PRIMARY)
    D.require_may_start(e, D.R.SUB)
    as_session(monkeypatch, SUB, env_session=ORCH)                    # a forged id is still a sub
    assert refused(D.require_may_start, e, D.R.PRIMARY)
    for who_ in (ORCH, PRIM):
        as_session(monkeypatch, who_)
        D.require_may_start(e, D.R.PRIMARY)
    at_owner_terminal(monkeypatch)
    D.require_may_start(e, D.R.PRIMARY)


def test_sweep_apply_is_for_the_orchestrator_and_the_owner(world, monkeypatch):
    e = world["entries"]
    for s in (SUB, PRIM):
        as_session(monkeypatch, s)
        text = refused(D.require_orchestrator_or_owner, e, "sweep --apply")
        assert "say" in text and "terminal" not in text.lower()
    as_session(monkeypatch, ORCH)
    D.require_orchestrator_or_owner(e, "sweep --apply")
    at_owner_terminal(monkeypatch)
    D.require_orchestrator_or_owner(e, "sweep --apply")


def test_a_refusal_names_the_orchestrator_route_not_a_terminal(world, monkeypatch):
    as_session(monkeypatch, SUB)
    text = refused(D.require_may_act, world["entries"], PRIM, "stop")
    assert "orchestrator" in text and "terminal" not in text.lower()


def test_lessons_changes_are_for_the_owner_and_the_orchestrator(world, monkeypatch):
    from gnomonkit_cmds import lessons as LS
    from gnomonkit_cmds import _common as C
    as_session(monkeypatch, SUB)
    with pytest.raises(C.CommandError) as err:
        LS._require_owner_or_orchestrator("`lessons retire`")
    assert "say" in str(err.value) and "terminal" not in str(err.value).lower()
    as_session(monkeypatch, PRIM)
    with pytest.raises(C.CommandError):
        LS._require_owner_or_orchestrator("`lessons pin`")
    as_session(monkeypatch, ORCH)
    LS._require_owner_or_orchestrator("`lessons reword`")
    at_owner_terminal(monkeypatch)
    LS._require_owner_or_orchestrator("`lessons pin`")


def _settings(monkeypatch, tmp_path, cap):
    cfg = tmp_path / "claude-cfg"
    cfg.mkdir()
    (cfg / "settings.json").write_text(json.dumps({"pluginConfigs": {"interjector@anywhere": {
        "options": {"max_sessions": cap}}}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))


def test_an_agents_session_cap_comes_from_the_settings_file_not_its_environment(world, monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, 3)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MAX_SESSIONS", "99")
    as_session(monkeypatch, SUB)
    assert D.saved_cap()[0] == 3
    at_owner_terminal(monkeypatch)
    assert D.saved_cap()[0] == 99                                     # a person's own shell keeps the variable


def _setting(monkeypatch, BS, value):
    monkeypatch.setattr(BS.R, "setting", lambda name, *a, **k: value if name == "board_token" else None)


@pytest.fixture(autouse=True)
def _no_real_filing(monkeypatch):
    """A refused board start files the owner's step through core's `work owner`; never for real in a test."""
    sys.path.insert(0, str(IJ))
    from interjector import ownerq as Q
    monkeypatch.setattr(Q, "run_core", lambda *a, **k: (1, "", "not filed in a test"))


def _filings(monkeypatch):
    """Stand in for the owner queue: what the board's refusal files, as (title, command, body) rows."""
    sys.path.insert(0, str(IJ))
    from interjector import ownerq as Q
    rows = []

    def fake(cwd, *argv, **kw):
        a = list(argv)
        rows.append((a[a.index("--title") + 1], a[a.index("--command") + 1], a[a.index("--body") + 1]))
        return 0, "filed", ""

    monkeypatch.setattr(Q, "run_core", fake)
    return rows


def test_a_token_only_in_the_old_setting_is_moved_to_the_file_for_the_owner_alone(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    audit = []
    monkeypatch.setattr(BS.GR, "audit_append", lambda row, *a, **k: audit.append(row))
    _setting(monkeypatch, BS, "tok-from-setting")
    at_owner_terminal(monkeypatch)
    assert not BS.token_path().exists()
    assert BS.get_token() == "tok-from-setting"                       # the phone's saved link keeps working
    assert BS.token_path().read_text(encoding="utf-8") == "tok-from-setting" and BS.from_setting_marker().exists()
    assert [r["note"] for r in audit] == ["token moved from the setting to the file"]
    assert "tok-from-setting" not in json.dumps(audit)                # logged without the value
    _setting(monkeypatch, BS, "a-different-setting")                  # from now on only the file is read
    assert BS.get_token() == "tok-from-setting" and G.board_token() == "tok-from-setting"
    assert G.board_proven({"GNOMONKIT_BOARD_ACTION": "tok-from-setting"})
    assert not G.board_proven({"GNOMONKIT_BOARD_ACTION": "a-different-setting"})


def test_a_session_that_planted_the_setting_cannot_have_it_become_the_token(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    rows = _filings(monkeypatch)
    _setting(monkeypatch, BS, "tok-a-session-chose")                  # a session can write the setting
    for who in (SUB, SUB):
        as_session(monkeypatch, who)
        with pytest.raises(PermissionError):
            BS.get_token()
        assert not BS.token_path().exists() and not BS.from_setting_marker().exists()   # nothing was written
    as_detached_child(monkeypatch)
    with pytest.raises(PermissionError):
        BS.get_token()
    assert not BS.token_path().exists()
    assert len(rows) == 1                                             # the owner's step is filed once, not per attempt
    title, command, body = rows[0]
    script = str(Path(BS.__file__).resolve().parents[1] / "skills" / "session-dispatch" / "dispatch.py")
    assert script in command and command.endswith("board --serve") and "<" not in command   # the real path
    assert command.startswith('python "') and sys.executable not in command   # not the refused caller's interpreter
    assert "undo" in body and str(BS.token_path()) in body


def test_after_the_documented_undo_a_later_refusal_files_the_step_again(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    rows = _filings(monkeypatch)
    _setting(monkeypatch, BS, "")
    as_session(monkeypatch, SUB)
    with pytest.raises(PermissionError):
        BS.get_token()
    assert len(rows) == 1 and BS.owner_step_marker().exists()
    at_owner_terminal(monkeypatch)
    BS.get_token()                                                    # the owner creates the token: the marker clears
    assert BS.token_path().exists() and not BS.owner_step_marker().exists()
    BS.token_path().unlink()                                          # the documented undo
    as_session(monkeypatch, SUB)
    with pytest.raises(PermissionError):
        BS.get_token()
    assert len(rows) == 2


def test_the_refusal_text_names_no_terminal_command(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    _filings(monkeypatch)
    as_session(monkeypatch, SUB)
    with pytest.raises(PermissionError) as e:
        BS.get_token()
    assert "dispatch.py" not in str(e.value) and "board --serve" not in str(e.value)


def test_the_owner_with_no_file_and_no_setting_has_a_token_made(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    _setting(monkeypatch, BS, "")
    at_owner_terminal(monkeypatch)
    tok = BS.get_token()
    assert len(tok) >= 32 and BS.token_path().read_text(encoding="utf-8") == tok
    assert not BS.from_setting_marker().exists()


def test_the_page_asks_for_a_rotation_while_the_token_came_from_the_setting(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import board as BD
    base = {"generated": 0, "counts": {}, "sessions": [], "switches": {"log": [], "unseen": 0}}
    assert "came from the old setting" not in BD.render(dict(base), live="t")
    sw = dict(base["switches"], token_from_setting=True)
    assert "came from the old setting" in BD.render(dict(base, switches=sw), live="t")


# ---- a process no person and no agent started: a sub can make one, so it is never the owner for these rights ----
def as_detached_child(monkeypatch):
    fake = lambda *a, **k: {"via": "script", "anonymous": True, "session": "", "problem": ""}      # noqa: E731
    for m in (G, D.GR):
        monkeypatch.setattr(m, "who", fake)


def test_a_detached_process_is_refused_every_right_this_change_adds(world, monkeypatch):
    from gnomonkit_cmds import lessons as LS
    from gnomonkit_cmds import _common as C
    e = world["entries"]
    as_detached_child(monkeypatch)
    assert D.caller_kind(e) == "sub"
    assert refused(D.require_may_act, e, SUB, "stop", own_project_primary=True)
    assert refused(D.require_may_act, e, SUB, "close", own_project_primary=True)
    assert refused(D.require_may_start, e, D.R.PRIMARY)
    assert "say" in refused(D.require_orchestrator_or_owner, e, "sweep --apply")
    assert refused(D.check_target_session, e, SUB)
    D.require_may_start(e, D.R.SUB)                                    # starting a sub is not widened
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    with pytest.raises(PermissionError):                               # nor may it make the board's token file
        BS.get_token()
    assert not BS.token_path().exists()
    with pytest.raises(C.CommandError):
        LS._require_owner_or_orchestrator("`lessons retire`")


def test_the_profile_guard_reads_the_file_it_is_asked_to_change(tmp_path):
    hooks = str(Path(__file__).resolve().parents[1] / "plugins" / "core" / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import grants_guard as GG
    prof = tmp_path / "personal.toml"
    prof.write_text('[communication]\nnote = "a"\n\n[blocks]\nheredoc = 1\n', encoding="utf-8")

    def hit(**ti):
        return GG._profile_text_hit(ti, str(prof))

    assert hit(old_string="heredoc = 1", new_string="heredoc = 0")                  # a value inside [blocks]
    assert hit(old_string="[blocks]", new_string="")
    assert not hit(old_string='note = "a"', new_string='note = "blocks and projects"')
    assert not hit(old_string='note = "a"', new_string='# root = 1\nnote = "b"')
    assert not hit(content='[communication]\nnote = "z"\n\n[blocks]\nheredoc = 1\n')    # same guarded values
    assert hit(content='[communication]\nnote = "a"\n')                                  # the table is gone
    assert not hit(old_string='note = "a"', new_string='note = "a"\n\n[dispatch]\nboard_token = "x"')  # no longer read
    assert hit(old_string='note = "a"', new_string='note = = "a"')                  # the after text does not parse
    prof.write_text('note = = 1\n[blocks]\nheredoc = 1\n', encoding="utf-8")        # the before text does not parse
    assert hit(old_string="heredoc = 1", new_string="heredoc = 0")
    assert not hit(old_string="note = = 1", new_string="note = 1")                  # the repair keeps the readable guarded values: allowed


def test_the_real_caller_finds_a_detached_process_in_a_process_table_with_no_session(world, monkeypatch):
    """No stub: the real who() reads a faked process table whose chain ends at a service host, not at a terminal
    and not under any Claude session."""
    from gnomonkit_cmds import lessons as LS
    from gnomonkit_cmds import _common as C
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    me = os.getpid()
    rows = [{"pid": me, "ppid": 7000, "name": "python.exe", "created": 300, "exe": "x"},
            {"pid": 7000, "ppid": 700, "name": "pythonw.exe", "created": 200, "exe": "x"},
            {"pid": 700, "ppid": 4, "name": "svchost.exe", "created": 100, "exe": "x"}]
    monkeypatch.setattr(G, "process_table", lambda: rows)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    G.forget_caller()
    c = G.who()
    assert c["anonymous"] and c["via"] != "terminal" and c["via"] != "board" and not c["session"]
    assert not G.is_owner(c)
    e = world["entries"]
    assert D.restricted_caller() and D.caller_kind(e) == "sub"
    assert refused(D.require_may_act, e, SUB, "stop", own_project_primary=True)
    assert "say" in refused(D.require_orchestrator_or_owner, e, "sweep --apply")
    with pytest.raises(PermissionError):
        BS.get_token()
    with pytest.raises(C.CommandError):
        LS._require_owner_or_orchestrator("`lessons pin`")


def test_a_detached_process_is_held_to_the_saved_session_cap_too(world, monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, 3)
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MAX_SESSIONS", "99")
    as_detached_child(monkeypatch)
    assert D.saved_cap()[0] == 3                                       # its own environment is not consulted
    assert refused(D.max_sessions, "0")                                # --max 0 cannot lift it


def test_a_board_start_without_a_token_file_is_a_plain_refusal_for_a_session(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    as_session(monkeypatch, SUB)
    assert not BS.token_path().exists()
    msg = refused(D.cmd_board_serve, type("A", (), {"port": 0})())
    assert "terminal" not in msg.lower() and "say" in msg and not BS.token_path().exists()
    as_detached_child(monkeypatch)
    assert "say" in refused(D.cmd_board_serve, type("A", (), {"port": 0})())


def test_an_install_with_a_token_file_sees_no_change_and_a_session_never_replaces_it(world, monkeypatch):
    sys.path.insert(0, str(IJ))
    from interjector import boardserver as BS
    BS.token_path().parent.mkdir(parents=True, exist_ok=True)
    BS.token_path().write_text("owner-made-token-0123456789", encoding="utf-8")
    as_session(monkeypatch, SUB)
    assert BS.get_token() == "owner-made-token-0123456789"
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOARD_TOKEN", "a-chosen-token-123456")
    assert BS.get_token() == "owner-made-token-0123456789"
    assert BS.token_path().read_text(encoding="utf-8") == "owner-made-token-0123456789"


def test_a_started_session_never_inherits_the_boards_proof(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "proof-value")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOARD_TOKEN", "proof-value-2")
    monkeypatch.setenv("KEEP_ME", "1")
    env = D.session_env({"GNOMONKIT_NO_ONBOARDING": "1"})
    assert "GNOMONKIT_BOARD_ACTION" not in env and "GNOMONKIT_DISPATCH_BOARD_TOKEN" not in env
    assert env["KEEP_ME"] == "1" and env["GNOMONKIT_NO_ONBOARDING"] == "1"
    assert "GNOMONKIT_BOARD_ACTION" not in D.session_env()


def test_a_started_session_does_not_take_the_scripted_pass_name(monkeypatch):
    monkeypatch.setenv(D.GH_CALLER_VAR, "dispatch poll")
    assert D.GH_CALLER_VAR not in D.session_env()
    assert "poll" in D.SCRIPTED_PASSES and "spawn" not in D.SCRIPTED_PASSES and "merge" not in D.SCRIPTED_PASSES


def test_start_and_its_first_turn_run_without_the_boards_proof():
    src = Path(D.__file__).read_text(encoding="utf-8")
    a = src.index("def start(project")
    start = src[a:src.index("\ndef ", a + 10)]
    assert "child_env = session_env(" in start and "dict(os.environ" not in start
    assert src.count("env=session_env()") == 1 and "timeout=limit, env=session_env()" in src   # the first-turn run too
    b = src.index("def board_runner")
    runner = src[b:src.index("\ndef ", b + 10)]
    assert "GNOMONKIT_BOARD_ACTION=BS.get_token()" in runner  # the one command the board runs still gets it


PROOF_VALUE = "board-proof-" + "p" * 20


def _hold_the_proof(world, monkeypatch):
    """This process as a command the board runs: the token file, and the proof in its environment."""
    p = world["home"] / "interjector" / "board_token"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(PROOF_VALUE, encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", PROOF_VALUE)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOARD_TOKEN", PROOF_VALUE)
    G.forget_caller()


def test_the_entry_point_decides_once_and_removes_the_proof_from_the_environment(world, monkeypatch):
    _hold_the_proof(world, monkeypatch)
    G.settle_proof()
    assert "GNOMONKIT_BOARD_ACTION" not in os.environ and "GNOMONKIT_DISPATCH_BOARD_TOKEN" not in os.environ
    assert G.board_proven() is True                  # a board-run command still counts as the board for its checks
    assert G.board_proven({"GNOMONKIT_BOARD_ACTION": "wrong"}) is False
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "wrong-" + "w" * 12)
    G.forget_caller()
    G.settle_proof()                                 # a wrong proof is decided as no proof, and is removed too
    assert "GNOMONKIT_BOARD_ACTION" not in os.environ and G.board_proven() is False


@pytest.mark.parametrize("entry", ["dispatch", "core", "say"])
def test_every_entry_point_settles_before_anything_else_runs(entry, world, monkeypatch):
    _hold_the_proof(world, monkeypatch)
    if entry == "dispatch":
        with pytest.raises(SystemExit):
            D.main(["--help"])
    elif entry == "core":
        sys.path.insert(0, str(ROOT / "plugins" / "core"))
        import gnomonkit as GK
        with pytest.raises(SystemExit):
            GK.main(["--help"])
    else:
        sys.path.insert(0, str(IJ))
        from interjector import __main__ as IM
        with pytest.raises(SystemExit):
            IM.main(["--help"])
    assert "GNOMONKIT_BOARD_ACTION" not in os.environ and "GNOMONKIT_DISPATCH_BOARD_TOKEN" not in os.environ


def test_no_child_a_command_starts_inherits_the_proof(world, monkeypatch, tmp_path):
    _hold_the_proof(world, monkeypatch)
    with pytest.raises(SystemExit):
        D.main(["--help"])
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def fake(cmd, *a, **kw):
        seen.append((list(cmd)[:2], dict(kw.get("env") if kw.get("env") is not None else os.environ)))
        return Done()

    monkeypatch.setattr(D.subprocess, "run", fake)
    monkeypatch.setattr(D.subprocess, "Popen", fake)
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    monkeypatch.setenv("GNOMONKIT_CODE_CMD", json.dumps([sys.executable, "-c", "pass"]))
    D.focus_folder(tmp_path)                                        # the editor launch
    D.spawn_watcher("sess-1", 5)                                    # the long-lived watcher
    from interjector import cleanup as CL
    monkeypatch.setattr(CL.subprocess, "run", fake)
    CL.git(tmp_path, "status")                                      # git run in a sub's worktree during archive
    assert len(seen) >= 2
    for cmd, env in seen:
        assert "GNOMONKIT_BOARD_ACTION" not in env and "GNOMONKIT_DISPATCH_BOARD_TOKEN" not in env, cmd


def test_an_edit_the_tool_may_match_loosely_is_judged_not_waved_through(tmp_path):
    hooks = str(Path(__file__).resolve().parents[1] / "plugins" / "core" / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import grants_guard as GG
    prof = tmp_path / "personal.toml"
    prof.write_text('[communication]\nnote = "a"  \n\n[blocks]\nheredoc = 1\n', encoding="utf-8")

    def hit(**ti):
        return GG._profile_text_hit(ti, str(prof))

    assert not hit(old_string="nothing like this is there", new_string="x")      # fails by itself: nothing changes
    assert hit(old_string='note = "a"\n\n[blocks]\nheredoc = 1', new_string='note = "a"\n')   # trailing blanks differ
    assert hit(old_string="note = \u201ca\u201d", new_string="note = 1")   # curly quotes: a loose match is refused


def test_the_profile_is_the_same_file_by_whatever_path_it_is_reached(tmp_path, monkeypatch):
    hooks = str(Path(__file__).resolve().parents[1] / "plugins" / "core" / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import grants_guard as GG
    prof = tmp_path / "personal.toml"
    prof.write_text("note = 1\n", encoding="utf-8")
    link = tmp_path / "other-name.toml"
    try:
        os.link(prof, link)                                   # a hard link: another path to the same file
    except OSError:
        pytest.skip("hard links are not available here")
    monkeypatch.setattr(GG, "profile_paths", lambda: {os.path.normcase(os.path.abspath(str(prof)))})
    assert GG.is_profile_path(str(prof)) and GG.is_profile_path(str(link))
    assert GG.is_profile_path("\\\\?\\" + str(prof)) if os.name == "nt" else True
    assert not GG.is_profile_path(str(tmp_path / "unrelated.toml"))

def test_a_profile_not_yet_written_is_matched_through_an_extended_length_prefix(tmp_path, monkeypatch):
    hooks = str(Path(__file__).resolve().parents[1] / "plugins" / "core" / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import grants_guard as GG
    prof = tmp_path / "later.toml"                                    # does not exist yet
    monkeypatch.setattr(GG, "profile_paths", lambda: {os.path.normcase(os.path.abspath(str(prof)))})
    assert GG.is_profile_path(str(prof))
    assert GG._strip_extended("\\\\?\\C:\\a\\b.toml") == "C:\\a\\b.toml"
    assert GG._strip_extended("\\\\?\\UNC\\srv\\share\\b.toml") == "\\\\srv\\share\\b.toml"
    assert GG._strip_extended("//?/C:/a/b.toml") == "C:\\a\\b.toml"
    assert GG._strip_extended("//?/UNC/srv/share/b.toml") == "\\\\srv\\share\\b.toml"
    if os.name == "nt":
        assert GG.is_profile_path("//?/" + str(prof).replace("\\", "/"))
        assert GG.is_profile_path("\\\\?\\" + str(prof))              # a Write that names it so is the profile too
    assert not GG.is_profile_path(str(tmp_path / "other.toml"))

def test_the_profile_guard_works_without_tomllib(tmp_path, monkeypatch):
    """Python below 3.11 has no tomllib: the guard reads the profile with the shared small reader instead of
    refusing every edit (or letting one through)."""
    hooks = str(Path(__file__).resolve().parents[1] / "plugins" / "core" / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import grants_guard as GG
    monkeypatch.setitem(sys.modules, "tomllib", None)               # import tomllib raises ModuleNotFoundError
    prof = tmp_path / "personal.toml"
    prof.write_text('[communication]\nnote = "a"\n\n[blocks]\nheredoc = 1\n', encoding="utf-8")

    def hit(**ti):
        return GG._profile_text_hit(ti, str(prof))

    assert GG._guarded_profile(prof.read_text(encoding="utf-8")) == {"blocks.heredoc": 1}
    assert hit(old_string="heredoc = 1", new_string="heredoc = 0")        # a guarded value: refused
    assert not hit(old_string='note = "a"', new_string='note = "b"')      # an unrelated value stays open
