"""The orchestrator's start load: `gnomonkit start-load` measures it, the lean start trims it.

Synthetic data only: a made-up transcript, GNOMONKIT_HOME, roles.json and board pick under tmp_path. The
measurement is checked against sizes this file builds itself, never against a real session's numbers.
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
HOOKS = CORE / "hooks"
for p in (str(CORE), str(HOOKS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from gnomonkit_cmds import startload as S  # noqa: E402


def att(kind, **fields):
    return {"type": "attachment", "attachment": dict(type=kind, **fields)}


def write(path, entries):
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")


MAP_TEXT = ("SKILL ROUTING MAP. Installed skills grouped.\n\n  about-to-ship: a, b\n\n"
            "HOW TO USE IT. Restate the ask.\n\nWHY. Because.")
PROFILE_TEXT = "USER PROFILE (demo). Apply these.\n  - OS: example"


@pytest.fixture
def transcript(tmp_path):
    t = tmp_path / "s.jsonl"
    write(t, [
        {"type": "custom-title", "customTitle": "x"},
        att("prompt_snapshot", systemPrompt="s" * 400),
        att("skill_listing", content="k" * 4000, skillCount=3, isInitial=True),
        att("deferred_tools_delta", addedNames=["t" * 10] * 50),
        att("hook_additional_context", hookEvent="SessionStart", content=[MAP_TEXT, PROFILE_TEXT]),
        {"type": "user", "message": {"role": "user", "content": "b" * 80}},
        {"type": "assistant", "isSidechain": True, "message": {"usage": {"input_tokens": 999}}},
        {"type": "assistant", "message": {"usage": {"input_tokens": 3, "cache_read_input_tokens": 0,
                                                    "cache_creation_input_tokens": 5000}}},
        att("skill_listing", content="late" * 1000),           # after the first turn: not start load
    ])
    return t


def test_the_total_is_the_first_main_turn(transcript):
    m = S.measure(str(transcript))
    assert m["total"] == 5003


def test_each_part_is_measured_and_the_rest_is_what_the_transcript_does_not_show(transcript):
    parts = {r["part"]: r for r in S.measure(str(transcript))["parts"]}
    assert parts["system prompt"]["chars"] == 400
    assert parts["skill list"]["tokens"] >= 1000 and "late" not in json.dumps(parts)
    assert parts["first prompt (brief or handoff)"]["chars"] == 80
    assert "SessionStart hook: USER PROFILE (demo)" in parts
    seen = sum(r["tokens"] for p, r in parts.items() if not p.startswith("rest"))
    assert parts["rest (tool definitions, framing)"]["tokens"] == 5003 - seen


def test_the_map_with_its_sections_is_one_block_marked_for_the_lean_start(transcript):
    parts = {r["part"]: r for r in S.measure(str(transcript))["parts"]}
    m = parts["SessionStart hook: SKILL ROUTING MAP"]
    assert m["chars"] >= len(MAP_TEXT) and m["lean"]
    assert not any(p.endswith(("HOW TO USE IT", "WHY")) for p in parts)
    assert not parts["SessionStart hook: USER PROFILE (demo)"]["lean"]


def test_the_report_names_each_part_and_the_estimate(transcript):
    out = S.render(S.measure(str(transcript)))
    assert "first turn: 5003 tokens" in out and "skill list" in out
    assert "left out of the orchestrator's lean start" in out and "estimated at 4 characters" in out


def test_a_session_id_finds_its_transcript_under_the_config_folder(tmp_path):
    d = tmp_path / "cfg" / "projects" / "demo"
    d.mkdir(parents=True)
    (d / "abc-123.jsonl").write_text("", encoding="utf-8")
    assert S.transcript_for("abc-123", str(tmp_path / "cfg")) == str(d / "abc-123.jsonl")
    assert S.transcript_for("../abc-123", str(tmp_path / "cfg")) == str(d / "abc-123.jsonl")   # no path walking
    assert S.transcript_for("", str(tmp_path / "cfg")) is None


def test_the_command_runs_and_refuses_without_a_transcript(transcript, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GNOMONKIT_", "CLAUDE_CODE_SESSION"))}
    env["CLAUDE_CONFIG_DIR"] = str(tmp_path / "none")
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), "start-load", "--transcript", str(transcript),
                        "--json"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["total"] == 5003
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), "start-load", "--session", "missing"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "no transcript" in r.stderr


# ---- the lean start ---------------------------------------------------------------------------------
@pytest.fixture
def orch(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")):
            monkeypatch.delenv(k, raising=False)
    home = tmp_path / "gk"
    (home / "dispatch").mkdir(parents=True)
    proj = tmp_path / "orchestrator-project"
    other = tmp_path / "other-project"
    proj.mkdir()
    other.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(home / "personal.toml"))
    (home / "usage-orders.json").write_text(json.dumps({"project": str(proj)}), encoding="utf-8")
    (home / "dispatch" / "roles.json").write_text(json.dumps({
        "orch-1": {"role": "primary", "project": str(proj), "sessionId": "orch-1"},
        "prim-2": {"role": "primary", "project": str(other), "sessionId": "prim-2"},
        "sub-3": {"role": "sub", "project": str(proj), "sessionId": "sub-3"},
        "old-4": {"role": "primary", "project": str(proj), "sessionId": "old-4", "retired": "2026-01-01"},
    }), encoding="utf-8")
    import gk_start
    return gk_start, proj, other, home, monkeypatch


def test_only_the_orchestrator_gets_the_lean_start(orch):
    G, proj, other, _home, _mp = orch
    assert G.lean({"session_id": "orch-1", "cwd": str(proj)})
    assert not G.lean({"session_id": "prim-2", "cwd": str(other)})          # a primary of another project
    assert not G.lean({"session_id": "sub-3", "cwd": str(proj)})            # a sub of the orchestrator project
    assert not G.lean({"session_id": "old-4", "cwd": str(proj)})            # a retired primary
    assert not G.lean({"session_id": "nobody", "cwd": str(proj)})           # not recorded, no role


def test_a_primary_not_recorded_yet_counts_by_its_dispatch_role(orch):
    G, proj, _other, _home, mp = orch
    mp.setenv("GNOMONKIT_DISPATCH_ROLE", "primary")
    assert G.lean({"session_id": "new-5", "cwd": str(proj)})


def test_full_gives_the_orchestrator_everything(orch):
    G, proj, _other, home, mp = orch
    (home / "personal.toml").write_text('[context]\norchestrator_start = "full"\n', encoding="utf-8")
    assert G.setting() == "full" and not G.lean({"session_id": "orch-1", "cwd": str(proj)})
    mp.setenv("GNOMONKIT_ORCHESTRATOR_START", "lean")                       # the environment name wins
    assert G.lean({"session_id": "orch-1", "cwd": str(proj)})


def test_no_orchestrator_project_means_no_lean_start(orch):
    G, proj, _other, home, _mp = orch
    (home / "usage-orders.json").unlink()
    assert not G.lean({"session_id": "orch-1", "cwd": str(proj)})


def _run_hook(module, payload, monkeypatch):
    import importlib
    mod = importlib.import_module(module)
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "stdout", out)
    mod.main()
    return out.getvalue()


def test_the_skill_map_is_left_out_of_the_orchestrator_start_only(orch):
    _G, proj, other, _home, mp = orch
    ev = {"hook_event_name": "SessionStart", "source": "startup"}
    assert _run_hook("session_skill_map", dict(ev, session_id="orch-1", cwd=str(proj)), mp) == ""
    assert "SKILL ROUTING MAP" in _run_hook("session_skill_map", dict(ev, session_id="prim-2", cwd=str(other)), mp)


def test_the_lessons_hook_keeps_only_pinned_ones_for_the_orchestrator(orch):
    import lessons_inject as LI
    _G, proj, other, _home, mp = orch
    items = [{"id": 1, "kind": "lesson", "pinned": True, "n": 1, "scope": "everywhere", "text": "pinned one"},
             {"id": 2, "kind": "lesson", "pinned": False, "n": 5, "scope": "everywhere", "text": "common one"}]

    import types
    real_c, real_l, real_t = LI._mods()
    L = types.SimpleNamespace(**{k: getattr(real_l, k) for k in dir(real_l) if not k.startswith("__")})
    L.lessons_off = lambda cwd: False
    L.load_for_hook = lambda: (items, None)
    L.always_load = lambda its, repo, skip=(): list(its)
    L.label = lambda i: "[L%d]" % i["id"]
    T = types.SimpleNamespace(**{k: getattr(real_t, k) for k in dir(real_t) if not k.startswith("__")})
    T.repo_name = lambda cwd: "demo"
    mp.setattr(LI, "_mods", lambda: (real_c, L, T))
    ev = {"hook_event_name": "SessionStart", "source": "startup"}
    _e, text, ids = LI.decide(dict(ev, session_id="orch-1", cwd=str(proj)))
    assert ids == ["[L1]"] and "pinned ones" in (text or "")
    _e, text, ids = LI.decide(dict(ev, session_id="prim-2", cwd=str(other)))
    assert sorted(ids) == ["[L1]", "[L2]"]
