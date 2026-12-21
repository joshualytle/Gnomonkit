"""The block registry (gk_blocks.py), the hooks that use it, `gnomonkit blocks`, and the README that lists them.

Synthetic data only: a made-up Gnomonkit home and personal profile under a temp dir; hook payloads are Python
objects, never shell text.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(CORE / "hooks"))
import gk_blocks as B  # noqa: E402

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SWITCHED = [b for b in B.BLOCKS if len(b["levels"]) > 1]
FIXED = [b for b in B.BLOCKS if len(b["levels"]) == 1]


@pytest.fixture
def gk(tmp_path, monkeypatch):
    """A made-up home with a personal profile path; every switch variable cleared."""
    home = tmp_path / "gk"
    home.mkdir()
    for b in B.BLOCKS:
        for var, _off in b["env"]:
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(home / "personal.toml"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE", raising=False)
    return home


def profile(home, text):
    (home / "personal.toml").write_text(text, encoding="utf-8")


def child_env(home, **more):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GNOMONKIT_") and not k.startswith("CLAUDE")}
    e.update(HOME=str(home), USERPROFILE=str(home), GNOMONKIT_HOME=str(home / ".gnomonkit"),
             GNOMONKIT_PERSONAL_PROFILE=str(home / "personal.toml"))
    e.update(more)
    return e


def hook(script, payload, home, **env):
    r = subprocess.run([sys.executable, str(script)], input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", env=child_env(home, **env), creationflags=NOWIN)
    return r.returncode, r.stdout, r.stderr


# ---- the registry --------------------------------------------------------------------------------
def test_registry_is_well_formed():
    ids = [b["id"] for b in B.BLOCKS]
    assert len(ids) == len(set(ids)) and set(ids) == set(B.BY_ID)
    for b in B.BLOCKS:
        assert b["plugin"] in ("core", "interjector")
        assert b["name"] and b["what"] and b["why"] and b["off"]
        assert b["default"] == "keep" and "keep" in b["levels"] and set(b["levels"]) <= {"keep", "warn", "off"}
        if len(b["levels"]) > 1:
            assert b["key"], "%s has a switch but no profile key" % b["id"]
        else:
            assert not b["env"] and not b["key"], "%s has no switch, so nothing may turn it off" % b["id"]


def test_the_two_plugin_copies_are_equal():
    assert (CORE / "hooks" / "gk_blocks.py").read_bytes() == (IJ / "hooks" / "gk_blocks.py").read_bytes()


def test_footer_names_gnomonkit_and_how_to_switch_off():
    for b in B.BLOCKS:
        f = B.footer(b["id"])
        assert "Gnomonkit's %s, not Claude Code" % b["name"] in f and b["off"] in f


def test_every_switch_has_a_profile_setting_or_an_existing_key():
    sys.path.insert(0, str(CORE))
    from gnomonkit_cmds import _common as C
    for b in SWITCHED:
        s = C.SCHEMA_BY_KEY.get(b["key"])
        assert s is not None, b["key"]
        for lv in b["levels"]:
            assert lv in s.choices or s.kind == "bool" or (b["id"] == "approval_watch" and lv in ("keep", "warn", "off"))


# ---- levels --------------------------------------------------------------------------------------
def test_default_is_keep(gk):
    assert all(B.level(b["id"]) == "keep" for b in B.BLOCKS)


@pytest.mark.parametrize("b", SWITCHED, ids=lambda b: b["id"])
def test_environment_off_wins_over_the_profile(gk, monkeypatch, b):
    if not b["env"]:
        pytest.skip("no variable")
    var, off = b["env"][0]
    monkeypatch.setenv(var, "off")
    assert B.level(b["id"]) == "off"


def test_profile_levels(gk):
    profile(gk, '[blocks]\ninterlock = "warn"\nheredoc = "off"\nreply_check = "warn"\nturn_end_nudge = "off"\n'
                '[work]\napproval_watch = "remind"\n')
    assert B.level("interlock") == "warn" and B.level("heredoc") == "off"
    assert B.level("reply_check") == "keep"            # warn is not one of its levels
    assert B.level("approval_watch") == "warn" and B.level("turn_end_nudge") == "off"


@pytest.mark.parametrize("b", FIXED, ids=lambda b: b["id"])
def test_a_block_without_a_switch_never_turns_off(gk, monkeypatch, b):
    profile(gk, '[blocks]\n%s = "off"\n' % b["id"])
    monkeypatch.setenv("GNOMONKIT_%s" % b["id"].upper(), "off")
    assert B.level(b["id"]) == "keep"


def test_unreadable_profile_leaves_blocks_on(gk):
    profile(gk, "this is [not toml")
    assert B.level("heredoc") == "keep"


# ---- the hooks -----------------------------------------------------------------------------------
HEREDOC = {"tool_name": "Bash", "tool_input": {"command": "cat <<EOF\n" + "a" + chr(92) + "b\nEOF"}}
DESTROY = {"tool_name": "Bash", "tool_input": {"command": "git push --force origin main"}}


@pytest.mark.parametrize("script,payload,bid", [
    (CORE / "hooks" / "heredoc_guard.py", HEREDOC, "heredoc"),
    (CORE / "hooks" / "destructive_interlock.py", DESTROY, "interlock"),
])
def test_blocking_hook_levels(tmp_path, script, payload, bid):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    rc, out, err = hook(script, payload, home)
    assert rc == 2 and "Gnomonkit's" in err and "not Claude Code" in err and "Switches: guard switches" in err
    assert "terminal" not in err
    profile(home, '[blocks]\n%s = "warn"\n' % bid)
    rc, out, err = hook(script, payload, home)
    assert rc == 0 and "additionalContext" in out and "not blocked" in out
    profile(home, '[blocks]\n%s = "off"\n' % bid)
    rc, out, err = hook(script, payload, home)
    assert (rc, out) == (0, "")
    profile(home, '[blocks]\n%s = "keep"\n' % bid)
    rc, out, err = hook(script, payload, home, **{[v for v, _ in B.BY_ID[bid]["env"]][0]: "off"})
    assert (rc, out) == (0, "")


def test_grants_guard_message_names_the_check(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(home / ".gnomonkit" / "grants.toml"),
                                                    "content": "x"}}
    rc, out, err = hook(CORE / "hooks" / "grants_guard.py", payload, home)
    assert rc == 2 and "Gnomonkit's protected-file guard, not Claude Code" in err and "no switch" in err


def test_a_shell_command_writing_the_trust_record_says_why(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    payload = {"tool_name": "Bash", "tool_input": {"command": "cp x.json " + str(home / ".claude.json")}}
    rc, out, err = hook(CORE / "hooks" / "grants_guard.py", payload, home)
    assert rc == 2 and "protected-file guard, not Claude Code" in err and "Read tool" in err
    # A line that only reads it goes through (#625).
    payload = {"tool_name": "Bash", "tool_input": {"command": "cat " + str(home / ".claude.json")}}
    rc, out, err = hook(CORE / "hooks" / "grants_guard.py", payload, home)
    assert rc == 0, err


def test_grants_guard_fail_safe_names_itself(monkeypatch, capsys):
    import importlib
    import io
    GG = importlib.import_module("grants_guard")

    def boom(_payload):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(GG, "check", boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_name": "SendMessage",
                                                               "tool_input": {"to": "x", "message": "y"}})))
    assert GG.main() == 2
    err = capsys.readouterr().err
    assert "Gnomonkit's grants-guard fail-safe, not Claude Code" in err
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_name": "Read", "tool_input": {"file_path": "a"}})))
    assert GG.main() == 0          # a failure on a call it doesn't guard lets the call through


def test_dispatch_cap_refusal_names_the_check():
    sys.path.insert(0, str(IJ / "hooks"))
    text = (IJ / "skills" / "session-dispatch" / "dispatch.py").read_text(encoding="utf-8")
    assert 'block_footer("dispatch_cap")' in text and 'block_footer("grants")' in text
    import importlib.util
    # Loaded under its own name: other tests import a different module called "dispatch".
    spec = importlib.util.spec_from_file_location(
        "dispatch_skill_under_test", IJ / "skills" / "session-dispatch" / "dispatch.py")
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    assert D.block_footer("dispatch_cap") == " " + B.footer("dispatch_cap")


def test_sync_guard_and_usage_allocation_messages_end_with_the_footer():
    for name in ("sync_guard.py", "usage_allocation.py"):
        text = (CORE / "hooks" / name).read_text(encoding="utf-8")
        assert "gk_blocks" in text and "footer(" in text, name


def test_worktree_guard_levels(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    script = IJ / "hooks" / "ij_worktree_guard.py"
    payload = {"tool_name": "EnterWorktree", "cwd": str(tmp_path), "session_id": "s1"}
    rc, out, err = hook(script, payload, home, GNOMONKIT_DISPATCH_ROLE="sub")
    reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "Gnomonkit's dispatched-session worktree guard, not Claude Code" in reason
    profile(home, '[blocks]\nworktree_guard = "off"\n')
    assert hook(script, payload, home, GNOMONKIT_DISPATCH_ROLE="sub")[1] == ""
    profile(home, "")
    assert hook(script, payload, home, GNOMONKIT_DISPATCH_ROLE="sub", GNOMONKIT_WORKTREE_GUARD="off")[1] == ""


def test_interjector_holds_carry_the_footer(gk, monkeypatch):
    sys.path.insert(0, str(IJ / "hooks"))
    sys.path.insert(0, str(IJ))
    import ij_reply_check as RC
    import ij_turn_end as TE
    monkeypatch.setattr(RC, "_check", lambda sid, pid, reply: "held")
    assert RC.check("s", "p", "r") == "held " + B.footer("reply_check")
    profile(gk, '[blocks]\nreply_check = "off"\n')
    assert RC.check("s", "p", "r") is None
    profile(gk, "[dispatch]\nturn_end_nudge = false\n")
    assert TE.check("s", "p") is None


# ---- the commands --------------------------------------------------------------------------------
def gnomonkit(home, *args, stdin=""):
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), *args], input=stdin, capture_output=True,
                       text=True, encoding="utf-8", env=child_env(home), creationflags=NOWIN)
    return r.returncode, r.stdout, r.stderr


def test_blocks_list_shows_every_block_in_plain_words(tmp_path):
    rc, out, err = gnomonkit(tmp_path, "blocks")
    assert rc == 0, err
    for b in B.BLOCKS:
        assert b["name"] in out and b["what"] in out and b["off"] in out
    rows = json.loads(gnomonkit(tmp_path, "blocks", "list", "--json")[1])
    assert [r["id"] for r in rows] == [b["id"] for b in B.BLOCKS] and rows[0]["switch"] is False


@pytest.mark.real_caller
def test_blocks_setup_and_profile_set_refuse_through_a_pipe(tmp_path):
    rc, out, err = gnomonkit(tmp_path, "blocks", "setup", stdin="off\n" * 20)
    assert rc != 0 and "answered by a person" in err + out
    rc, out, err = gnomonkit(tmp_path, "profile", "set", "blocks.interlock=off")
    assert rc != 0 and "refused" in err + out and "board" in err + out
    assert not (tmp_path / "personal.toml").exists()


def test_setup_status_points_at_blocks(tmp_path):
    rc, out, err = gnomonkit(tmp_path, "setup", "status")
    assert rc == 0 and "gnomonkit blocks" in out.replace("`", "") or "blocks" in out


# ---- the README matches the code -----------------------------------------------------------------
def _sentence(text):
    flat = " ".join(text.split())
    m = re.search(r"Only these checks ever block or hold: (.+?)\. `gnomonkit blocks`", flat)
    assert m, "the core README's list of blocks is missing"
    return m.group(1)


def test_core_readme_lists_exactly_the_registry():
    listed = _sentence((CORE / "README.md").read_text(encoding="utf-8"))
    names = [n.strip() for n in re.split(r",\s*(?:and\s+)?|\s+and\s+", re.sub(r"\(.*?\)", "", listed)) if n.strip()]
    names = [re.sub(r"^the ", "", n) for n in names]
    assert names == [b["name"] for b in B.BLOCKS], names


def test_each_plugin_readme_mentions_its_own_blocks():
    core = (CORE / "README.md").read_text(encoding="utf-8")
    ij = " ".join((IJ / "README.md").read_text(encoding="utf-8").split())
    for b in B.BLOCKS:
        if b["plugin"] == "interjector":
            assert b["name"] in ij or b["name"].replace("dispatched-session ", "") in ij, b["id"]
    assert "gnomonkit blocks setup" in core and "gnomonkit blocks setup" in ij


# Hook files that can refuse a call, hold a turn or block a prompt, and the block each one is. A new hook
# that blocks must be added here and to gk_blocks.BLOCKS, or this test fails.
BLOCKING_FILES = {
    "plugins/core/hooks/grants_guard.py": {"grants", "protected_files", "fail_closed"},
    "plugins/core/hooks/ci_guard.py": {"ci_runners"},
    "plugins/core/hooks/op_token_guard.py": {"op_token"},
    "plugins/core/hooks/checker_guard.py": {"checker_write"},
    "plugins/core/hooks/sync_guard.py": {"sync_guard"},
    "plugins/core/hooks/destructive_interlock.py": {"interlock"},
    "plugins/core/hooks/heredoc_guard.py": {"heredoc"},
    "plugins/core/hooks/game_guard.py": {"game_mode"},
    "plugins/core/hooks/approval_watch.py": {"approval_watch"},
    "plugins/core/hooks/usage_allocation.py": {"usage_allocation"},
    "plugins/interjector/hooks/interject_hook.py": {"history_check"},
    "plugins/interjector/hooks/ij_worktree_guard.py": {"worktree_guard"},
    "plugins/interjector/hooks/ij_retired.py": {"retired_forward"},
}
# Modules that only build the text of a hold; interject_hook.py is what blocks the turn with it.
HOLD_FILES = {"plugins/interjector/hooks/ij_reply_check.py": {"reply_check"},
              "plugins/interjector/hooks/ij_turn_end.py": {"turn_end_nudge"},
              # Not a hook: session dispatch's own refusal to start one more background session.
              "plugins/interjector/skills/session-dispatch/dispatch.py": {"dispatch_cap"}}
_MARKERS = re.compile(r"return 2\b|sys\.exit\(2\)|\"permissionDecision\": \"deny\"|\"decision\": \"block\"")
NOT_BLOCKS = {"plugins/core/hooks/dispatch.py", "plugins/core/hooks/session_profile.py",
              "plugins/core/hooks/gk_grants.py", "plugins/interjector/hooks/gk_grants.py",
              "plugins/interjector/hooks/ij_naming.py", "plugins/interjector/hooks/ij_orchestrate.py",
              "plugins/interjector/hooks/ij_store.py", "plugins/core/hooks/trust_autodiscover.py",
              "plugins/core/hooks/gk_trust.py", "plugins/interjector/hooks/gk_trust.py"}


def test_every_hook_that_blocks_is_in_the_registry():
    found = set()
    for plugin in ("core", "interjector"):
        for p in sorted((ROOT / "plugins" / plugin / "hooks").glob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if p.name.startswith("test_") or rel in NOT_BLOCKS:
                continue
            if _MARKERS.search(p.read_text(encoding="utf-8")):
                found.add(rel)
    assert found == set(BLOCKING_FILES), (found ^ set(BLOCKING_FILES))
    covered = set().union(*BLOCKING_FILES.values(), *HOLD_FILES.values())
    assert covered == set(B.BY_ID), covered ^ set(B.BY_ID)
    for rel in [*BLOCKING_FILES, *HOLD_FILES]:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "gk_blocks" in text or "footer" in text or "_footer" in text, "%s doesn't name its block" % rel
