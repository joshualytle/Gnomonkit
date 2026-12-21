"""`gnomonkit tokens`, the `op` guard and the session-variable hand-over: which stored tokens which projects'
sessions may read, and a way to use one without reading it.

Synthetic data only: made-up variable names and fake values built from fragments at run time, a made-up
Gnomonkit home and project folders under a temp dir. No real token, vault or account appears here.
"""
import io
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(CORE))
sys.path.insert(0, str(CORE / "hooks"))

import gnomonkit  # noqa: E402
import gk_tokens as T  # noqa: E402
import op_token_guard as O  # noqa: E402
import token_note  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import tokens as TK  # noqa: E402

VAR = "EXAMPLE_API_" + "KEY"                # a made-up variable name
OP_VAR = "EXAMPLE_VAULT_" + "ACCESS"
FAKE = "fake-" + "value-" + "0042"          # a made-up value, never a real one


class Home(type(Path())):
    """The Gnomonkit home folder, which also knows where the made-up projects are."""


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_", "CLAUDE_CODE_SESSION_ID")):
            monkeypatch.delenv(k, raising=False)
    for n in (VAR, OP_VAR):
        monkeypatch.delenv(n, raising=False)
    gk = Home(tmp_path / "gk")
    gk.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("CLAUDECODE", "1")          # the checks apply: this is an agent's shell
    projects = tmp_path / "projects"
    for name in ("alpha-app", "beta-tool", "gamma-lib"):
        (projects / name / ".git").mkdir(parents=True)
    monkeypatch.chdir(projects / "alpha-app")
    C._CACHE.clear()
    gk.projects = projects
    yield gk
    C._CACHE.clear()


def write(home, text):
    (home / T.NAME).write_text(text, encoding="utf-8")


def file_text(projects, var=VAR, extra=""):
    alpha = (projects / "alpha-app").as_posix()
    return ('version = 1\n%s\n[[token]]\nvariable = "%s"\nprojects = ["%s"]\n' % (extra, var, alpha))


def tokens(capsys, *argv):
    rc = gnomonkit.main(["tokens", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def owner_shell(monkeypatch):
    """The owner's own shell: a made-up process table with no Claude session among this process's parents (the
    owner checks read ancestry, not just the terminal), and no agent variables."""
    import gk_grants as GK
    for v in GK.HINT_VARS:
        monkeypatch.delenv(v, raising=False)
    me = os.getpid()
    monkeypatch.setattr(GK, "process_table", lambda: [
        {"pid": me, "ppid": 990202, "name": "python.exe", "created": 300},
        {"pid": 990202, "ppid": 990201, "name": "bash.exe", "created": 200},
        {"pid": 990201, "ppid": 1, "name": "explorer.exe", "created": 100, "exe": "C:\\Windows\\explorer.exe"}])
    monkeypatch.setattr(GK, "_system_exe", lambda exe, windows=None: bool(exe))   # a root must sit in a system folder
    monkeypatch.setattr(GK, "_console", lambda stream: True)    # the owner is at a console
    GK.forget_caller()
    monkeypatch.setattr(GK, "runtime_sessions", lambda: [])


def as_terminal(monkeypatch):
    owner_shell(monkeypatch)
    monkeypatch.setattr(C, "is_terminal", lambda *a, **k: True)
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)


# ---- the decision -----------------------------------------------------------------------------------
def test_no_file_refuses_everything(home):
    d = T.decide(VAR, home.projects / "alpha-app")
    assert not d.allowed and "no entries yet" in d.reason


def test_an_entry_allows_its_project_only(home):
    write(home, file_text(home.projects))
    assert T.decide(VAR, home.projects / "alpha-app").allowed
    assert not T.decide(VAR, home.projects / "beta-tool").allowed
    assert not T.decide("OTHER_VAR", home.projects / "alpha-app").allowed


def test_a_worktree_counts_as_its_project(home):
    write(home, file_text(home.projects))
    wt = home.projects / "alpha-app.worktrees" / "fix"
    wt.mkdir(parents=True)
    assert T.decide(VAR, G_root(wt)).allowed


def G_root(folder):
    import gk_grants as G
    return G.repo_root(folder)


def test_patterns_children_descendants_anywhere(home):
    p = home.projects.as_posix()
    write(home, 'version = 1\n[[token]]\nvariable = "%s"\nprojects = ["%s/*"]\n' % (VAR, p))
    assert T.decide(VAR, home.projects / "gamma-lib").allowed
    write(home, 'version = 1\n[[token]]\nvariable = "%s"\nprojects = ["*"]\n' % VAR)
    assert T.decide(VAR, home.projects / "gamma-lib").allowed


@pytest.mark.parametrize("bad", [
    'version = 1\n[[token]]\nvariable = "PATH"\nprojects = ["*"]\n',               # a reserved name
    'version = 1\n[[token]]\nvariable = "has space"\nprojects = ["*"]\n',          # not a variable name
    'version = 1\n[[token]]\nvariable = "X"\nprojects = []\n',                       # nothing allowed
    'version = 1\n[[token]]\nvariable = "X"\nprojects = ["relative/dir"]\n',        # not absolute
    'version = 1\nsurprise = 1\n',                                                   # unknown key
    'version = 2\n',
])
def test_a_file_with_a_problem_refuses_everything(home, bad):
    write(home, bad)
    assert not T.load().ok
    assert not T.decide("X", home.projects / "alpha-app").allowed


def test_a_person_at_a_terminal_needs_no_entry(home, monkeypatch):
    d = T.decide(VAR, home.projects / "alpha-app", checked=False)
    assert d.allowed and d.unchecked


# ---- the values ------------------------------------------------------------------------------------
def test_user_value_prefers_the_environment(home, monkeypatch):
    monkeypatch.setenv(VAR, FAKE)
    assert T.user_value(VAR) == FAKE
    assert T.user_value("EXAMPLE_NOT_SET_" + "ANYWHERE") is None


def test_session_env_adds_only_what_is_missing(home, monkeypatch):
    write(home, 'version = 1\nsession_vars = ["%s", "%s"]\n' % (VAR, OP_VAR))
    monkeypatch.setenv(OP_VAR, "already-there")
    monkeypatch.setattr(T, "user_value", lambda name, env=None: FAKE if name == VAR else None)
    assert T.session_env() == {VAR: FAKE}                  # OP_VAR is in the environment already: not replaced
    write(home, "version = 2\n")
    assert T.session_env() == {}                            # a bad file hands over nothing


def test_dispatch_adds_the_variables_to_the_session_environment(home, monkeypatch):
    sys.path.insert(0, str(IJ / "hooks"))
    sys.path.insert(0, str(IJ / "skills" / "session-dispatch"))
    sys.path.insert(0, str(IJ))
    import importlib.util
    spec = importlib.util.spec_from_file_location("sd_dispatch_under_test", IJ / "skills" / "session-dispatch" / "dispatch.py")
    dispatch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dispatch)
    write(home, 'version = 1\nsession_vars = ["%s"]\n' % VAR)
    monkeypatch.setattr(T, "user_value", lambda name, env=None: FAKE)
    assert dispatch.session_token_env() == {VAR: FAKE}
    write(home, "not toml [")
    assert dispatch.session_token_env() == {}


# ---- run -------------------------------------------------------------------------------------------
def child(code):
    return [sys.executable, "-c", code]


def test_run_hands_the_value_to_the_command_and_masks_it(home, monkeypatch, capsys):
    write(home, file_text(home.projects))
    monkeypatch.setenv(VAR, FAKE)
    code = "import os,sys; v=os.environ[%r]; print('got', len(v)); print(v); print(v, file=sys.stderr)" % VAR
    rc, out, err = tokens(capsys, "run", "--var", VAR, "--", *child(code))
    assert rc == 0
    assert "got %d" % len(FAKE) in out
    assert FAKE not in out and FAKE not in err
    assert TK.MASK in out and TK.MASK in err


def test_run_passes_the_commands_exit_code(home, monkeypatch, capsys):
    write(home, file_text(home.projects))
    monkeypatch.setenv(VAR, FAKE)
    rc, _out, _err = tokens(capsys, "run", "--var", VAR, "--", *child("import sys; sys.exit(7)"))
    assert rc == 7


def test_run_refuses_a_project_that_is_not_allowed_and_names_the_owners_command(home, monkeypatch, capsys):
    write(home, file_text(home.projects))
    monkeypatch.setenv(VAR, FAKE)
    monkeypatch.chdir(home.projects / "beta-tool")
    rc, out, err = tokens(capsys, "run", "--var", VAR, "--", *child("print('should not run')"))
    assert rc == 2
    assert "should not run" not in out
    assert "tokens allow --var %s --project" % VAR in err
    assert FAKE not in out + err


def test_run_with_no_file_names_the_owners_command(home, monkeypatch, capsys):
    monkeypatch.setenv(VAR, FAKE)
    rc, _out, err = tokens(capsys, "run", "--var", VAR, "--", *child("pass"))
    assert rc == 2 and "tokens allow --var %s" % VAR in err


def test_run_says_when_the_variable_is_not_stored(home, monkeypatch, capsys):
    write(home, file_text(home.projects))
    monkeypatch.setattr(T, "user_value", lambda name, env=None: None)
    rc, _out, err = tokens(capsys, "run", "--var", VAR, "--", *child("pass"))
    assert rc == 2 and "not set" in err


def test_run_needs_a_command(home, capsys):
    write(home, file_text(home.projects))
    rc, _out, err = tokens(capsys, "run", "--var", VAR)
    assert rc == 2 and "no command" in err


def test_run_audits_names_never_values(home, monkeypatch, capsys):
    write(home, file_text(home.projects))
    monkeypatch.setenv(VAR, FAKE)
    tokens(capsys, "run", "--var", VAR, "--", *child("pass"))
    log = (home / "tokens" / "audit.jsonl").read_text(encoding="utf-8")
    assert VAR in log and FAKE not in log


def test_check_reports_the_decision(home, capsys):
    write(home, file_text(home.projects))
    rc, out, _ = tokens(capsys, "check", "--var", VAR, "--project", str(home.projects / "alpha-app"))
    assert rc == 0 and "allowed" in out
    rc, out, _ = tokens(capsys, "check", "--var", VAR, "--project", str(home.projects / "gamma-lib"), "--json")
    assert rc == 2 and json.loads(out)["allowed"] is False


# ---- the owner's commands ---------------------------------------------------------------------------
@pytest.mark.parametrize("argv", [
    ("allow", "--var", VAR, "--project", "*"),
    ("revoke", "1"),
    ("session-vars", "add", VAR),
    ("op-var", OP_VAR),
])
def test_owner_commands_refuse_an_agent_and_change_nothing(home, capsys, argv):
    rc, _out, err = tokens(capsys, *argv)
    assert rc == 2 and "on the board" in err and "terminal" not in err
    assert not (home / T.NAME).exists()


def test_allow_writes_the_entry_with_a_backup_and_a_log(home, monkeypatch, capsys):
    as_terminal(monkeypatch)
    alpha = str(home.projects / "alpha-app")
    rc, out, _ = tokens(capsys, "allow", "--var", VAR, "--project", alpha)
    assert rc == 0, out
    loaded = T.load()
    assert loaded.ok and [e.variable for e in loaded.entries] == [VAR]
    tokens(capsys, "allow", "--var", VAR, "--project", str(home.projects / "beta-tool"))
    assert (home / (T.NAME + ".bak")).exists()
    assert len(T.load().entries) == 2
    assert "tokens-allow" in (home / "tokens" / "audit.jsonl").read_text(encoding="utf-8")


def test_allow_rejects_bad_names_and_patterns(home, monkeypatch, capsys):
    as_terminal(monkeypatch)
    assert tokens(capsys, "allow", "--var", "PATH", "--project", "*")[0] == 2
    assert tokens(capsys, "allow", "--var", VAR, "--project", "relative")[0] == 2
    assert not (home / T.NAME).exists()


def test_revoke_session_vars_and_op_var(home, monkeypatch, capsys):
    as_terminal(monkeypatch)
    tokens(capsys, "allow", "--var", VAR, "--project", str(home.projects / "alpha-app"))
    assert tokens(capsys, "session-vars", "add", OP_VAR)[0] == 0
    assert tokens(capsys, "op-var", OP_VAR)[0] == 0
    loaded = T.load()
    assert loaded.session_vars == [OP_VAR] and loaded.op_var == OP_VAR and len(loaded.entries) == 1
    assert tokens(capsys, "session-vars", "remove", OP_VAR)[0] == 0
    assert tokens(capsys, "op-var", "none")[0] == 0
    assert tokens(capsys, "revoke", "1")[0] == 0
    loaded = T.load()
    assert loaded.ok and not loaded.entries and not loaded.session_vars and loaded.op_var is None
    assert tokens(capsys, "revoke", "1")[0] == 2


def test_a_file_with_a_problem_is_never_overwritten(home, monkeypatch, capsys):
    as_terminal(monkeypatch)
    write(home, "version = 2\n")
    rc, _out, err = tokens(capsys, "allow", "--var", VAR, "--project", "*")
    assert rc == 2 and "left as it is" in err
    assert (home / T.NAME).read_text(encoding="utf-8") == "version = 2\n"


def test_list_never_shows_a_value(home, monkeypatch, capsys):
    write(home, file_text(home.projects, extra='session_vars = ["%s"]\nop_var = "%s"' % (VAR, OP_VAR)))
    monkeypatch.setenv(VAR, FAKE)
    rc, out, _ = tokens(capsys, "list")
    assert rc == 0 and VAR in out and OP_VAR in out and FAKE not in out
    rc, out, _ = tokens(capsys, "list", "--json")
    assert json.loads(out)["op_var"] == OP_VAR and FAKE not in out


# ---- the `op` guard ---------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "op read op://vault/item/field",
    "cd x && op item list",
    "echo hi | op inject",
    'bash -c "op whoami"',
    "C:/tools/op.exe read x",
    "FOO=1; op read x",
])
def test_op_calls_are_refused_without_the_variable(cmd):
    assert O.refused(cmd, OP_VAR, env={})


@pytest.mark.parametrize("cmd", [
    "op --version",
    "op help",
    "git commit -m \"the op guard needs a variable\"",
    "echo op read x",
    "ls /tmp/stop",
    "gnomonkit tokens run --var %s -- op read x" % OP_VAR,       # loads it inline
    "$env:%s = (...); op read x" % OP_VAR.lower(),
])
def test_other_commands_pass(cmd):
    assert not O.refused(cmd, OP_VAR, env={})


def test_the_variable_in_the_environment_lets_op_through():
    assert not O.refused("op read x", OP_VAR, env={OP_VAR: FAKE})


def run_guard(monkeypatch, command, tool="Bash"):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_name": tool, "session_id": "s1",
                                                              "tool_input": {"command": command}})))
    return O.main()


def test_the_guard_is_off_until_the_owner_names_the_variable(home, monkeypatch, capsys):
    assert run_guard(monkeypatch, "op read x") == 0
    write(home, 'version = 1\nop_var = "%s"\n' % OP_VAR)
    assert run_guard(monkeypatch, "op read x") == 2
    err = capsys.readouterr().err
    assert OP_VAR in err and "tokens run --var %s -- op" % OP_VAR in err and FAKE not in err
    assert run_guard(monkeypatch, "git status") == 0
    assert run_guard(monkeypatch, "op read x", tool="Read") == 0
    monkeypatch.setenv(OP_VAR, FAKE)
    assert run_guard(monkeypatch, "op read x") == 0


def test_a_broken_file_never_blocks_the_shell(home, monkeypatch):
    write(home, "version = 2\nop_var = [\n")
    assert run_guard(monkeypatch, "op read x") == 0


def test_the_session_note_names_the_variable_and_the_fix(home, monkeypatch, capsys):
    token_note.main()
    assert capsys.readouterr().out == ""
    write(home, 'version = 1\nop_var = "%s"\n' % OP_VAR)
    token_note.main()
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart"
    assert OP_VAR in out["additionalContext"] and "tokens run --var" in out["additionalContext"]
    assert FAKE not in out["additionalContext"]


# ---- the copies and the registry --------------------------------------------------------------------
def test_interjector_copy_of_gk_tokens_is_identical():
    assert (CORE / "hooks" / "gk_tokens.py").read_bytes() == (IJ / "hooks" / "gk_tokens.py").read_bytes()
