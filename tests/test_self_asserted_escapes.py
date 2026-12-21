"""A flag a session passes is not an authority: --max, --session and --yes follow the caller's own record.

The check follows the session's own roles record: a caller that clears its environment reads as a person and is
not stopped by it (item 536 moves every check to process ancestry). An agent session with no record counts as a
sub. Synthetic ids and names only; the roles record is a dict handed to the code, never a file on this machine."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "core" / "hooks"))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import ram as RAM  # noqa: E402

ME = "-".join(["aaaa1111", "me"])
OTHER = "-".join(["bbbb2222", "other"])
PARENT = "-".join(["cccc3333", "parent"])
ORCH = "-".join(["dddd4444", "orch"])
CHILD = "-".join(["eeee5555", "child"])
GHOST = "-".join(["ffff6666", "ghost"])        # a session id with no roles record


@pytest.fixture
def D(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_MAX_SESSIONS", raising=False)
    monkeypatch.delenv("GNOMONKIT_DISPATCH_MAX", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_escapes_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def store_of():
    return {
        ME: {"role": "sub", "name": "p:sub-me", "sessionId": ME, "parent_id": PARENT, "orchestrator_id": ORCH},
        OTHER: {"role": "sub", "name": "p:sub-other", "sessionId": OTHER, "parent_id": PARENT},
        CHILD: {"role": "sub", "name": "p:sub-child", "sessionId": CHILD, "parent_id": ME},
        PARENT: {"role": "primary", "name": "p:main", "sessionId": PARENT},
        ORCH: {"role": "primary", "name": "o:main", "sessionId": ORCH},
    }


def entries_of():
    return [{"id": k[:8], "sessionId": k, "name": store_of()[k]["name"], "cwd": "/w/p"} for k in store_of()]


@pytest.fixture
def as_caller(D, monkeypatch):
    def go(me=ME):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", me)
        monkeypatch.setattr(D.R, "load", store_of)
        monkeypatch.setattr(D.B, "fetch_agents", lambda: (entries_of(), None))
        return entries_of()
    return go


def save_option(value):
    """The plugin's max_sessions option as the user's settings file holds it (an agent reads it from there, never
    from its own environment), merged into any settings already saved under the temporary config folder."""
    cfg = Path(os.environ["CLAUDE_CONFIG_DIR"])
    cfg.mkdir(exist_ok=True)
    f = cfg / "settings.json"
    cur = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    cur["pluginConfigs"] = {"interjector@gnomonkit": {"options": {"max_sessions": value}}}
    f.write_text(json.dumps(cur), encoding="utf-8")


# ---- --max ------------------------------------------------------------------------------------
def test_an_agent_cannot_raise_the_cap_with_the_flag(D, monkeypatch):
    save_option("3")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    with pytest.raises(D.Refused) as err:
        D.max_sessions(5)
    assert "only lower" in str(err.value) and "terminal" not in str(err.value).lower()
    with pytest.raises(D.Refused):
        D.max_sessions(0)                       # no cap is the biggest raise of all


def save_in_settings(tmp_path, value):
    """A synthetic user settings file under the temporary config folder the fixture points at."""
    cfg = tmp_path / "cfg"
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(json.dumps({"env": {"GNOMONKIT_DISPATCH_MAX": value}}), encoding="utf-8")


def test_an_environment_value_above_the_saved_cap_is_ignored_with_one_note(D, monkeypatch, capsys):
    save_option("3")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", "9")
    assert D.max_sessions() == 3
    err = capsys.readouterr().err
    assert "ignored" in err and "max_sessions option" in err and "terminal" not in err.lower()
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", "0")
    assert D.max_sessions() == 3
    assert capsys.readouterr().err == ""         # once per process


def test_an_environment_value_above_the_default_is_ignored(D, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", str(D.DEFAULT_MAX + 1))
    assert D.max_sessions() == D.DEFAULT_MAX
    assert "ignored" in capsys.readouterr().err


def test_a_cap_saved_in_the_settings_file_is_the_saved_cap(D, monkeypatch, tmp_path, capsys):
    save_in_settings(tmp_path, "12")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    assert D.max_sessions() == 12
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", "12")        # inherited, equal to the saved cap: not an override
    assert D.max_sessions() == 12
    assert capsys.readouterr().err == ""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", "20")
    assert D.max_sessions() == 12
    err = capsys.readouterr().err
    assert "ignored" in err and "env block of the user settings file" in err


def test_the_option_wins_over_the_settings_file(D, monkeypatch, tmp_path):
    save_in_settings(tmp_path, "12")
    save_option("2")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    assert D.max_sessions() == 2


def test_the_flag_above_the_saved_cap_is_refused_and_names_where_it_is_saved(D, monkeypatch, tmp_path):
    save_in_settings(tmp_path, 4)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    with pytest.raises(D.Refused) as err:
        D.max_sessions(5)
    assert "env block of the user settings file" in str(err.value) and "terminal" not in str(err.value).lower()
    assert D.max_sessions(2) == 2


def test_a_missing_or_malformed_settings_file_falls_back(D, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    assert D.max_sessions() == D.DEFAULT_MAX                  # no file
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    for text in ("{not json", json.dumps({"env": "x"}), json.dumps({"env": {"GNOMONKIT_DISPATCH_MAX": "many"}}),
                 json.dumps([1]), json.dumps({"env": {"GNOMONKIT_DISPATCH_MAX": True}})):
        (cfg / "settings.json").write_text(text, encoding="utf-8")
        assert D.max_sessions() == D.DEFAULT_MAX, text
    (cfg / "settings.json").unlink()
    (cfg / "settings.json").mkdir()                           # unreadable
    assert D.max_sessions() == D.DEFAULT_MAX


def test_a_project_settings_file_is_never_read(D, monkeypatch, tmp_path):
    proj = tmp_path / "proj" / ".claude"
    proj.mkdir(parents=True)
    (proj / "settings.json").write_text(json.dumps({"env": {"GNOMONKIT_DISPATCH_MAX": "99"}}), encoding="utf-8")
    monkeypatch.chdir(tmp_path / "proj")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    assert D.max_sessions() == D.DEFAULT_MAX


def test_an_agent_may_lower_the_cap_by_flag_or_environment(D, monkeypatch):
    save_option("3")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    assert D.max_sessions(2) == 2 and D.max_sessions(3) == 3 and D.max_sessions() == 3
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", "2")
    assert D.max_sessions() == 2
    assert D.max_sessions(1) == 1


def test_a_person_at_a_terminal_still_sets_any_cap(D, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MAX_SESSIONS", "3")
    assert D.max_sessions(9) == 9 and D.max_sessions(0) == 0
    monkeypatch.setenv("GNOMONKIT_DISPATCH_MAX", "9")
    assert D.max_sessions() == 3                # the saved option still wins over the override, as before


def test_with_no_cap_saved_an_agent_may_pass_one(D, monkeypatch):
    save_option("0")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", ME)
    assert D.max_sessions(4) == 4


# ---- --session (done, pr and label share check_target_session) ---------------------------------
def test_a_sub_marking_another_session_done_is_refused(D, as_caller):
    entries = as_caller()
    with pytest.raises(D.Refused) as err:
        D.check_target_session(entries, OTHER)
    assert "Leave --session out" in str(err.value) and "terminal" not in str(err.value).lower()
    assert D.main(["done", "--session", OTHER]) == 2


def test_a_sub_recording_a_pr_for_another_session_is_refused(D, as_caller):
    as_caller()
    assert D.main(["pr", "12", "--session", OTHER]) == 2


def test_a_sub_labelling_for_another_session_is_refused(D, as_caller, tmp_path):
    as_caller()
    assert D.main(["label", str(tmp_path), "--session", OTHER]) == 2


def test_a_sub_may_name_itself_or_a_session_it_started(D, as_caller):
    entries = as_caller()
    for target in (ME, ME[:8], "p:sub-me", CHILD, "p:sub-child"):
        D.check_target_session(entries, target)


def test_a_sub_may_not_name_its_own_parent_or_orchestrator(D, as_caller):
    entries = as_caller()
    for target in (PARENT, ORCH, "p:main"):
        with pytest.raises(D.Refused):
            D.check_target_session(entries, target)


def test_an_agent_with_no_roles_record_counts_as_a_sub(D, as_caller):
    entries = as_caller(GHOST)
    assert D.caller_is_sub(entries)
    with pytest.raises(D.Refused):
        D.check_target_session(entries, OTHER)
    D.check_target_session(entries, GHOST)       # itself is always allowed
    assert D.main(["done", "--session", OTHER]) == 2
    assert D.main(["pr", "12", "--session", OTHER]) == 2


def test_a_primary_may_act_on_its_own_sub(D, as_caller):
    entries = as_caller(PARENT)
    D.check_target_session(entries, ME)
    D.check_target_session(entries, "p:sub-other")


def test_a_person_at_a_terminal_may_name_any_session(D, monkeypatch):
    monkeypatch.setattr(D.R, "load", store_of)
    D.check_target_session(entries_of(), OTHER)


# ---- --yes ------------------------------------------------------------------------------------
def _spy(D, monkeypatch):
    logged = []
    monkeypatch.setattr(D.GR, "audit_append", lambda rec, path=None: logged.append(rec) or True)
    return logged


def test_health_fix_yes_is_refused_from_a_sub_and_logged(D, as_caller, monkeypatch):
    as_caller()
    logged = _spy(D, monkeypatch)
    assert D.main(["health", "--fix", "--yes"]) == 2
    assert logged and logged[0]["caller"] == "p:sub-me" and logged[0]["event"] == "yes"


def test_health_fix_yes_with_no_roles_record_is_refused_and_logged_with_the_caller(D, as_caller, monkeypatch):
    as_caller(GHOST)
    logged = _spy(D, monkeypatch)
    assert D.main(["health", "--fix", "--yes"]) == 2
    assert logged == [{"event": "yes", "command": "health --fix --yes", "caller": GHOST}]


def test_health_fix_yes_from_the_orchestrator_is_logged_and_passes(D, as_caller, monkeypatch):
    as_caller(ORCH)                              # a recorded primary, distinct from the stand-in sub ME
    logged = _spy(D, monkeypatch)
    monkeypatch.setattr(D.K, "pinned", lambda: set())
    monkeypatch.setattr(D, "_claude_json", lambda *a: {"loggedIn": True})
    D.main(["health", "--fix", "--yes"])
    assert logged == [{"event": "yes", "command": "health --fix --yes", "caller": "o:main"}]


def _ram_args():
    return type("A", (), {"clean": True, "apply": True, "yes": True, "close_vscode": False, "health": False,
                          "json": False})()


def _ram_caller(monkeypatch, me):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", me)
    monkeypatch.setattr(RAM.GR, "roles_store", store_of)
    logged = []
    monkeypatch.setattr(RAM.GR, "audit_append", lambda rec, path=None: logged.append(rec) or True)
    monkeypatch.setattr(RAM, "_is_terminal", lambda: False)
    return logged


def test_ram_apply_yes_is_refused_from_a_sub_and_logged(monkeypatch):
    logged = _ram_caller(monkeypatch, ME)
    monkeypatch.setattr(RAM, "collect", lambda: pytest.fail("a refused run must not start collecting"))
    with pytest.raises(C.CommandError) as err:
        RAM.cmd_ram(_ram_args())
    assert "orchestrator" in str(err.value) and "terminal" not in str(err.value).lower()
    assert logged == [{"event": "yes", "command": "ram --apply --yes", "caller": "p:sub-me"}]


def test_ram_apply_yes_with_no_roles_record_is_refused_and_logged_with_the_caller(monkeypatch):
    logged = _ram_caller(monkeypatch, GHOST)
    monkeypatch.setattr(RAM, "collect", lambda: pytest.fail("a refused run must not start collecting"))
    with pytest.raises(C.CommandError):
        RAM.cmd_ram(_ram_args())
    assert logged == [{"event": "yes", "command": "ram --apply --yes", "caller": GHOST}]


def test_ram_apply_yes_from_the_orchestrator_is_logged_and_runs(monkeypatch):
    logged = _ram_caller(monkeypatch, ORCH)
    monkeypatch.setattr(RAM, "collect", lambda: RAM.build({}, [], [], [], [], []))
    monkeypatch.setattr(RAM, "apply", lambda r, close: 0)
    assert RAM.cmd_ram(_ram_args()) == 0
    assert logged[0]["caller"] == "o:main"
