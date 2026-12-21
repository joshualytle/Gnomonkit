"""Preferences, part 1: the reader must report what the real component uses today, key by key.

Each test sets one source the real component reads (the plugin option, the environment name, the profile,
the state file, the saved settings), asks the component's own function, asks the reader, and compares.
A key with no callable to ask is listed in UNVERIFIED with the reason, and a key a later part adds is
LATER; the last tests fail if any catalogue key is in none of the three groups, or in two.

Synthetic data only: made-up profiles under tmp_path, the real environment cleared first.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks"), str(IJ), str(IJ / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_prefs as P  # noqa: E402
import gk_prefs_catalogue as K  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402

DISPATCH = IJ / "skills" / "session-dispatch" / "dispatch.py"
MOVED = {"dispatch.paused_projects": "projects.paused"}          # schema key -> catalogue key
DROPPED = {"acknowledged.disclaimer", "delivery.ci_runner_projects"}
REVERSE = {v: k for k, v in MOVED.items()}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A clean environment: no GNOMONKIT_* or plugin option, a made-up home, profile and settings folder."""
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")) or k in ("BELUGA_HOME", "CLAUDE_CONFIG_DIR"):
            monkeypatch.delenv(k, raising=False)
    home, cc = tmp_path / "gk", tmp_path / "cc"
    home.mkdir()
    cc.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(home / "personal.toml"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cc))

    class W:
        pass
    w = W()
    w.home, w.cc, w.mp = home, cc, monkeypatch
    w.reader = lambda restricted=False: P.Reader(home=str(home), env=dict(os.environ), restricted=restricted)
    return w


def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return json.dumps(list(v))
    if isinstance(v, str):
        return json.dumps(v)
    return repr(v)


def set_profile(w, key, value):
    table, name = key.split(".", 1)
    (w.home / "personal.toml").write_text("[%s]\n%s = %s\n" % (table, name, toml_value(value)), encoding="utf-8")


def env_text(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return ",".join(v)
    return str(v)


def probe(p):
    """A valid value that is not the default, for the key's kind; None when there is none to be had."""
    kind = p.kind
    cands = {"choice": list(p.choices), "bool": [True, False], "int": [7, 3, 50, 2, 1], "number": [0.5, 7, 3],
             "list": [("probe-a", "probe-b")], "text": ["probe-text"], "path": ["probe-path"],
             "repo": ["owner/repo"], "tracker": ["owner/repo"]}.get(kind, [])
    base = P.normalise(p, p.default)[0] if p.default is not None else None
    for c in cands:
        v, problem = P.normalise(p, c)
        if problem is None and v != base:
            return c
    return None


def need(module, name):
    """The function a parity test compares against; a missing one fails the test (a skip once hid a wrong name)."""
    fn = getattr(module, name, None)
    assert callable(fn), "%s has no callable %s: the parity test has nothing to compare with" % (module.__name__, name)
    return fn


def same(a, b):
    def n(x):
        return tuple(x) if isinstance(x, (list, tuple)) else x
    return n(a) == n(b)


# ---- family A: the schema keys, against _common.setting ----------------------------------------------------
SCHEMA_KEYS = [s.key for s in C.SCHEMA if s.key not in DROPPED and s.store == "personal"
               and MOVED.get(s.key, s.key) not in P._SPECIAL]


def _cases_a():
    out = []
    for k in SCHEMA_KEYS:
        out += [pytest.param(k, "default", id=k + ":default"), pytest.param(k, "profile", id=k + ":profile")]
        if C.SCHEMA_BY_KEY[k].option:
            out += [pytest.param(k, "option", id=k + ":option"), pytest.param(k, "env", id=k + ":env"),
                    pytest.param(k, "option-beats-env", id=k + ":option-beats-env")]
    return out


@pytest.mark.parametrize("skey,scenario", _cases_a())
def test_a_schema_key_reads_as_the_common_setting_does(world, skey, scenario):
    p = K.BY_KEY[MOVED.get(skey, skey)]
    s = C.SCHEMA_BY_KEY[skey]
    v = probe(p)
    if v is None and scenario != "default":
        pytest.skip("no probe value for this kind")
    if scenario == "profile":
        set_profile(world, skey, v)
    elif scenario in ("option", "env", "option-beats-env"):
        other = "other-" + env_text(v)
        if scenario == "option":
            world.mp.setenv("CLAUDE_PLUGIN_OPTION_" + s.option, env_text(v))
        elif scenario == "env":
            world.mp.setenv("GNOMONKIT_" + s.option, env_text(v))
        else:
            world.mp.setenv("CLAUDE_PLUGIN_OPTION_" + s.option, env_text(v))
            world.mp.setenv("GNOMONKIT_" + s.option, other)
    real, _src = C.setting(skey)
    want, problem = P.normalise(p, real) if real is not None else (None, None)
    assert problem is None, (skey, real, problem)
    got = world.reader().get(p.key).value
    assert same(got, want), (skey, scenario, got, want)


# ---- family B: the dispatch table, against roles.setting ----------------------------------------------------
def _roles():
    import interjector.roles as R
    return R


ROLE_NAMES = {}


def _role_names():
    if not ROLE_NAMES:
        for name in _roles().DEFAULTS:
            for key in ("dispatch." + name, {"revive": "autonomy.revive", "paused_projects": "projects.paused"}.get(name)):
                if key and key in K.BY_KEY and key not in P._SPECIAL:
                    ROLE_NAMES[key] = name
    return ROLE_NAMES


ROLE_KEYS = sorted({"dispatch." + n for n in ("primary_model", "sub_model", "primary_effort", "sub_effort", "limit_resume",
                    "auto_stop", "stop_timeout_minutes", "tab_seconds", "cleanup_threshold", "orphan_grace_minutes",
                    "restart_window_minutes", "worktrees_root", "archive_after_days", "plan_cap", "plan_projects", "limit_hold_margin",
                    "limit_hold_rate", "limit_resume_stagger_minutes", "limit_resume_ceiling_pct",
                    "limit_resume_every_minutes", "keep_branches", "answers_ingest_count",
                    "health_every_hours", "health_max_replacements", "budget_auto_raise_cap", "health_timer", "usage_watch_timer",
                    "stop_enforce", "stop_enforce_recheck_minutes", "stop_enforce_exempt_hours", "trust_monitor",
                    "login_watch", "login_warn_days", "login_urgent_days",
                    "wake_digest_command", "route_command", "wake_digest_min", "routine_settle", "digest_every_minutes",
                    "wake_classes", "orchlog_wake_hours", "watch_resend_hours", "watch_judge", "watch_timer",
                    "watch_judge_route", "watch_judge_model", "watch_judge_key_command", "watch_judge_pass_cap",
                    "watch_judge_day_cap", "sub_remote_control", "branch_limit",
                    "routine_host", "routine_model", "routine_runner", "owner_page_html", "owner_page_artifact", "drain_relay",
                    "standing_headings",
                    "keep_working", "keep_working_idle_minutes", "keep_working_sub_idle_minutes", "turn_end_remind_minutes",
                    "answers_ingest_sessions", "answers_ingest_unclear", "answers_ingest_dependent",
                    "answers_ingest_start", "answers_ingest_model", "start_rules", "judge", "judge_model",
                    "primary_keeps_background_commands")} | {"autonomy.revive", "projects.paused"})


def _role_of(key):
    return {"autonomy.revive": "revive", "projects.paused": "paused_projects"}.get(key) or key.split(".", 1)[1]


@pytest.mark.parametrize("key", ROLE_KEYS)
@pytest.mark.parametrize("scenario", ["default", "profile", "env"])
def test_a_dispatch_key_reads_as_the_dispatch_setting_does(world, key, scenario):
    R = _roles()
    name = _role_of(key)
    p = K.BY_KEY[key]
    v = probe(p)
    if v is None and scenario != "default":
        pytest.skip("no probe value for this kind")
    if scenario == "profile":
        set_profile(world, "dispatch." + name, v)
    elif scenario == "env":
        world.mp.setenv("GNOMONKIT_DISPATCH_" + name.upper(), env_text(v))
    real = R.setting(name)
    if isinstance(real, str) and p.kind == "list":
        real = tuple(x.strip() for x in real.split(",") if x.strip())
    got = world.reader().get(key).value
    assert same(got, real), (key, scenario, got, real)


# ---- special readers ---------------------------------------------------------------------------------------
def _usage():
    import gk_usage
    return gk_usage


def test_limit_orders_matches_the_usage_module_for_every_state_of_the_file(world):
    f = world.home / "usage-orders.json"
    assert world.reader().get("autonomy.limit_orders").value is _usage().orders()["on"] is True      # no file
    for body in ('{"on": false, "project": "demo", "seen": []}', '{"on": true, "project": "demo", "seen": []}',
                 '{"project": "demo"}', '{"on": "yes"}', "{not json", "[1, 2]", ""):
        f.write_text(body, encoding="utf-8")
        assert world.reader().get("autonomy.limit_orders").value == _usage().orders()["on"], body


def _dispatch_module():
    spec = importlib.util.spec_from_file_location("dispatch_under_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("dispatch_under_test", mod)
    spec.loader.exec_module(mod)
    return mod


def _settings(world, body):
    (world.cc / "settings.json").write_text(json.dumps(body), encoding="utf-8")


PERSON_ENVS = [{}, {"GNOMONKIT_DISPATCH_MAX": "4"}, {"GNOMONKIT_DISPATCH_MAX": "20"}, {"GNOMONKIT_DISPATCH_MAX": "0"},
               {"GNOMONKIT_DISPATCH_MAX": "-3"}, {"GNOMONKIT_DISPATCH_MAX": "lots"},
               {"CLAUDE_PLUGIN_OPTION_MAX_SESSIONS": "3"},
               {"CLAUDE_PLUGIN_OPTION_MAX_SESSIONS": "3", "GNOMONKIT_DISPATCH_MAX": "5"}]


@pytest.mark.parametrize("envs", PERSON_ENVS, ids=lambda e: ",".join("%s=%s" % kv for kv in e.items()) or "nothing")
def test_max_sessions_for_a_person_matches_dispatch(world, envs):
    D = _dispatch_module()
    world.mp.setattr(D, "restricted_caller", lambda: False)
    for k, v in envs.items():
        world.mp.setenv(k, v)
    assert world.reader(restricted=False).get("dispatch.max_sessions").value == D.max_sessions()


SAVED = [None,
         {"pluginConfigs": {"interjector@x": {"options": {"max_sessions": "6"}}}},
         {"pluginConfigs": {"interjector@x": {"options": {"max_sessions": 6}}}},
         {"env": {"GNOMONKIT_DISPATCH_MAX": "5"}},
         {"env": {"GNOMONKIT_DISPATCH_MAX": "0"}},
         {"pluginConfigs": {"interjector@x": {"options": {"max_sessions": "6"}}}, "env": {"GNOMONKIT_DISPATCH_MAX": "5"}},
         {"pluginConfigs": {"other@x": {"options": {"max_sessions": "6"}}}},
         {"pluginConfigs": {"interjector@x": {"options": {"max_sessions": True}}}},
         {"env": {"GNOMONKIT_DISPATCH_MAX": "many"}}]
RESTRICTED_ENVS = [{}, {"GNOMONKIT_DISPATCH_MAX": "2"}, {"GNOMONKIT_DISPATCH_MAX": "20"}, {"GNOMONKIT_DISPATCH_MAX": "0"},
                   {"CLAUDE_PLUGIN_OPTION_MAX_SESSIONS": "3"}]


@pytest.mark.parametrize("envs", RESTRICTED_ENVS, ids=lambda e: ",".join("%s=%s" % kv for kv in e.items()) or "nothing")
@pytest.mark.parametrize("saved", range(len(SAVED)))
def test_max_sessions_for_an_agent_matches_dispatch(world, saved, envs):
    D = _dispatch_module()
    world.mp.setattr(D, "restricted_caller", lambda: True)
    world.mp.setattr(D, "_CAP_NOTE_SHOWN", True)
    if SAVED[saved] is not None:
        _settings(world, SAVED[saved])
    for k, v in envs.items():
        world.mp.setenv(k, v)
    assert world.reader(restricted=True).get("dispatch.max_sessions").value == D.max_sessions()


def test_max_sessions_with_an_unreadable_settings_file_matches_dispatch(world):
    D = _dispatch_module()
    world.mp.setattr(D, "restricted_caller", lambda: True)
    (world.cc / "settings.json").write_text("{broken", encoding="utf-8")
    assert world.reader(restricted=True).get("dispatch.max_sessions").value == D.max_sessions()


ALERTS = [None, '["notify", "--now"]', '["notify", ""]', "[]", "notify", '{"a": 1}', "[1, 2]", "not json"]


@pytest.mark.parametrize("raw", ALERTS)
@pytest.mark.parametrize("where", ["env", "profile"])
def test_alert_command_matches_dispatch_and_ramwatch(world, raw, where):
    from gnomonkit_cmds import ramwatch
    D = _dispatch_module()
    if raw is not None:
        if where == "env":
            world.mp.setenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raw)
        else:
            try:
                val = json.loads(raw)
            except ValueError:
                pytest.skip("a profile holds a TOML value, not JSON text")
            set_profile(world, "dispatch.alert_command", val)
    want = D.alert_command()
    assert ramwatch.alert_command() == want
    assert list(world.reader().get("dispatch.alert_command").value or ()) == (want or [])


BACKENDS = [None, '["beluga"]', '["Beluga", "claude", "beluga"]', '["nope"]', "[]", "not json", '"beluga"', "{}"]


@pytest.mark.parametrize("raw", BACKENDS)
@pytest.mark.parametrize("where", ["env", "profile"])
def test_backends_match_the_backend_reader(world, raw, where):
    from interjector import backends as BK
    if raw is not None:
        if where == "env":
            world.mp.setenv("GNOMONKIT_DISPATCH_BACKENDS", raw)
        else:
            try:
                val = json.loads(raw)
            except ValueError:
                pytest.skip("a profile holds a TOML value, not JSON text")
            set_profile(world, "dispatch.backends", val)
    names, _problems = BK.enabled_names()
    assert list(world.reader().get("dispatch.backends").value) == list(names)


def test_the_beluga_folder_matches_every_source_in_the_backends_order(world):
    from interjector import backends as BK
    r = world.reader
    assert Path(os.path.expanduser(r().get("dispatch.beluga_home").value)) == BK.beluga_home()
    world.mp.setenv("BELUGA_HOME", "/fixture/beluga-env")
    assert Path(r().get("dispatch.beluga_home").value) == BK.beluga_home() == Path("/fixture/beluga-env")
    set_profile(world, "dispatch.beluga_home", "/fixture/beluga-profile")
    assert Path(r().get("dispatch.beluga_home").value) == BK.beluga_home() == Path("/fixture/beluga-profile")
    world.mp.setenv("GNOMONKIT_DISPATCH_BELUGA_HOME", "/fixture/beluga-dispatch")
    assert Path(r().get("dispatch.beluga_home").value) == BK.beluga_home() == Path("/fixture/beluga-dispatch")


HOSTS = [None, '[{"name": "box", "ssh": ["-p", "22", "user@box"]}]', "[]", "not json", '{"a": 1}', '["box"]']


@pytest.mark.parametrize("raw", HOSTS)
@pytest.mark.parametrize("where", ["env", "profile"])
def test_hosts_match_the_raw_entries_the_host_reader_starts_from(world, raw, where):
    from interjector import hosts as H
    if raw is not None:
        if where == "env":
            world.mp.setenv("GNOMONKIT_DISPATCH_HOSTS", raw)
        else:
            try:
                val = json.loads(raw)
            except ValueError:
                pytest.skip("a profile holds a TOML value, not JSON text")
            if not isinstance(val, list):
                pytest.skip("a profile list is a list")
            (world.home / "personal.toml").write_text("[dispatch]\nhosts = %s\n" % json.dumps(val), encoding="utf-8")
    items, _problems = H._entries()
    got = world.reader().get("dispatch.hosts").value
    assert json.loads(json.dumps(list(got))) == json.loads(json.dumps(items))


def _grants():
    import gk_grants as G
    return G


def _folder(tmp_path, name):
    f = tmp_path / name
    f.mkdir()
    return f


ROOT_SETUPS = ["none", "option", "env", "both-different", "both-same", "env-missing-folder", "option-missing-folder",
               "env-spaces", "option-spaces", "env-relative", "profile", "profile-missing", "env-beats-profile"]


@pytest.mark.parametrize("setup", ROOT_SETUPS)
def test_the_projects_root_is_the_folder_the_grants_guard_uses(world, setup, tmp_path):
    G = _grants()
    a, b, c = _folder(tmp_path, "from-option"), _folder(tmp_path, "from-env"), _folder(tmp_path, "from-profile")
    mp = world.mp
    if setup in ("option", "both-different", "both-same", "env-missing-folder"):
        mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", str(a))
    if setup in ("env", "both-different", "env-beats-profile"):
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(b))
    if setup == "both-same":
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(a))
    if setup == "env-missing-folder":
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(tmp_path / "not-there"))
    if setup == "option-missing-folder":
        mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", str(tmp_path / "not-there"))
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(b))
    if setup == "env-spaces":
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", "   ")
        mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", str(a))
    if setup == "option-spaces":
        mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", "   ")
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(b))
    if setup == "env-relative":
        mp.setenv("GNOMONKIT_PROJECTS_ROOT", "relative/folder")
        mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", str(a))
    if setup in ("profile", "env-beats-profile"):
        (world.home / "personal.toml").write_text("[projects]\nroot = %s\n" % json.dumps(str(c)), encoding="utf-8")
    if setup == "profile-missing":
        (world.home / "personal.toml").write_text("[projects]\nroot = %s\n" % json.dumps(str(tmp_path / "gone")), encoding="utf-8")
    want = need(G, "default_root")()
    got = world.reader().get("projects.root").value
    assert (got or None) == want, (setup, got, want)


def test_the_projects_root_never_names_the_home_folder_or_a_drive_root(world):
    G = _grants()
    for bad in (os.path.expanduser("~"), os.path.abspath(os.sep)):
        world.mp.setenv("GNOMONKIT_PROJECTS_ROOT", bad)
        assert (world.reader().get("projects.root").value or None) == G.default_root() is None


def test_two_different_projects_roots_are_named_in_check_and_in_explain(world, tmp_path):
    a, b = _folder(tmp_path, "from-option"), _folder(tmp_path, "from-env")
    world.mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", str(a))
    world.mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(b))
    r = world.reader()
    assert Path(r.get("projects.root").value) == b                      # the grants guard's folder
    res = r.check()
    assert res["ok"] is False and len(res["divergent"]) == 1 and "grants guard" in res["divergent"][0]
    assert str(a) in res["divergent"][0]
    assert "grants guard" in r.explain("projects.root")
    # dispatch reads the option first, as given
    assert Path(_dispatch_module().setting("PROJECTS_ROOT", "GNOMONKIT_PROJECTS_ROOT")) == a


def test_projects_roots_that_agree_are_not_reported(world, tmp_path):
    a = _folder(tmp_path, "one-folder")
    world.mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", str(a))
    world.mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(a))
    res = world.reader().check()
    assert res["divergent"] == [] and "grants guard" not in world.reader().explain("projects.root")


def test_a_blank_option_shadows_the_environment_name_in_dispatch_so_the_two_are_reported(world, tmp_path):
    b = _folder(tmp_path, "from-env")
    world.mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", "   ")
    world.mp.setenv("GNOMONKIT_PROJECTS_ROOT", str(b))
    assert _dispatch_module().setting("PROJECTS_ROOT", "GNOMONKIT_PROJECTS_ROOT") is None
    r = world.reader()
    assert Path(r.get("projects.root").value) == b == Path(_grants().default_root())
    res = r.check()
    assert res["ok"] is False and len(res["divergent"]) == 1 and "grants guard" in res["divergent"][0]
    assert "no folder" in res["divergent"][0]
    assert "grants guard" in r.explain("projects.root")


def test_a_blank_option_with_nothing_else_set_is_not_a_divergence(world):
    world.mp.setenv("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT", "   ")
    assert world.reader().check()["divergent"] == []


BLOCK_IDS = {"blocks.heredoc": "heredoc", "blocks.history_check": "history_check", "blocks.interlock": "interlock",
             "blocks.reply_check": "reply_check", "blocks.worktree_guard": "worktree_guard",
             "blocks.retired_forward": "retired_forward",
             "blocks.turn_end_nudge": "turn_end_nudge"}


@pytest.mark.parametrize("key", sorted(BLOCK_IDS))
@pytest.mark.parametrize("setup", ["none", "profile-off", "profile-warn", "profile-junk", "env-off", "env-warn"])
def test_a_block_level_matches_gk_blocks(world, key, setup):
    import gk_blocks as B
    block = BLOCK_IDS[key]
    table = B.BY_ID.get(block)
    assert table is not None, "gk_blocks has no block %s" % block
    if len(table["levels"]) < 2:
        pytest.skip("this block has no switch")
    if setup.startswith("profile"):
        val = {"profile-off": "off", "profile-warn": "warn", "profile-junk": "sideways"}[setup]
        if val not in table["levels"] and setup != "profile-junk":
            pytest.skip("this block has no such level")
        (world.home / "personal.toml").write_text('[blocks]\n%s = "%s"\n' % (block, val), encoding="utf-8")
    elif setup.startswith("env"):
        pairs = tuple(table.get("env") or ())
        if not pairs:
            pytest.skip("this block has no environment name")
        for var, off in pairs:
            world.mp.setenv(var, ("off" if off == "*" else off) if setup == "env-off" else "warn")
    want = B.level(block)
    got = world.reader().get(key).value
    if block == "turn_end_nudge":                    # the hook also honours the older dispatch switch
        import interjector.roles as R
        if R.setting("turn_end_nudge") is False:
            want = "off"
    assert got == want, (key, setup, got, want)


@pytest.mark.parametrize("key,env", [("memory.history", "GNOMONKIT_HISTORY"), ("memory.lessons", "GNOMONKIT_LESSONS")])
@pytest.mark.parametrize("setup", ["none", "env-on", "env-off", "profile-on", "profile-off"])
def test_a_memory_feature_matches_the_common_helper(world, key, env, setup):
    world.mp.setattr(C, "memory_backend", lambda *a, **k: None, raising=False)
    if setup == "env-on":
        world.mp.setenv(env, "on")
    elif setup == "env-off":
        world.mp.setenv(env, "off")
    elif setup.startswith("profile"):
        (world.home / "personal.toml").write_text("[memory]\n%s = %s\n" % (key.split(".")[1], toml_value("on" if setup == "profile-on" else "off")),
                                                  encoding="utf-8")
    on, _why = C.memory_feature(key, env)
    got = world.reader().get(key).value
    if setup == "none":
        assert got == "auto" and isinstance(on, bool)         # auto: the helper then looks for a memory backend
    else:
        assert {"on": True, "off": False}[got] is on, (got, on)


@pytest.mark.parametrize("setup", ["none", "env-off", "env-on", "env-0", "env-none", "env-junk", "env-spaces",
                                   "profile-false", "profile-true", "profile-text", "env-beats-profile"])
def test_auto_handoff_matches_the_context_watch_reading(world, setup):
    if setup.startswith("env"):
        world.mp.setenv("GNOMONKIT_AUTO_HANDOFF", {"env-spaces": "   ", "env-junk": "maybe",
                                                   "env-beats-profile": "off"}.get(setup, setup.split("-", 1)[1]))
    if setup.startswith("profile") or setup == "env-beats-profile":
        val = {"profile-false": "false", "profile-true": "true", "profile-text": '"no"'}.get(setup, "true")
        (world.home / "personal.toml").write_text("[context]\nauto_handoff = %s\n" % val, encoding="utf-8")
    import context_watch as W
    want = need(W, "auto_handoff")()
    assert world.reader().get("context.auto_handoff").value is want


@pytest.mark.parametrize("setup", ["none", "env", "profile", "env-beats-profile"])
def test_the_naming_templates_match_the_naming_scheme(world, setup):
    import ij_naming as N
    if setup in ("profile", "env-beats-profile"):
        (world.home / "personal.toml").write_text(
            '[naming]\nprimary = "{repo}-p-{task}"\nsub = "{repo}-s-{task}"\nprefix = "px"\n', encoding="utf-8")
    if setup in ("env", "env-beats-profile"):
        world.mp.setenv("GNOMONKIT_NAMING_PRIMARY", "{task}@{repo}")
    s = N.scheme()
    r = world.reader()
    assert r.get("naming.primary").value == s.primary
    assert r.get("naming.sub").value == s.sub
    assert r.get("naming.prefix").value == s.prefix


def test_the_machine_kind_matches_the_common_helper(world):
    assert world.reader().get("machine.kind").value == (C.machine_kind() or P.K.BY_KEY["machine.kind"].default)
    (world.home / "machine.toml").write_text('kind = "personal"\n', encoding="utf-8")
    assert world.reader().get("machine.kind").value == C.machine_kind() == "personal"


FEATURE_VALUES = ["", "off", "OFF", " off ", "0", "false", "no", "NO", "on", "1", "yes", "true", "maybe", "   ", "of"]


def _feature_env(world, name, raw):
    if raw != "":
        world.mp.setenv(name, raw)


@pytest.mark.parametrize("raw", FEATURE_VALUES, ids=repr)
def test_owner_queue_matches_the_owner_queue_module(world, raw):
    import interjector.ownerq as Q
    _feature_env(world, "GNOMONKIT_OWNER_QUEUE", raw)
    assert world.reader().get("features.owner_queue").value is need(Q, "enabled")()


@pytest.mark.parametrize("raw", FEATURE_VALUES, ids=repr)
def test_mcp_autostart_matches_the_mcp_command(world, raw):
    from gnomonkit_cmds import mcp
    _feature_env(world, "GNOMONKIT_MCP_AUTOSTART", raw)
    assert world.reader().get("features.mcp_autostart").value is need(mcp, "autostart")()


@pytest.mark.parametrize("raw", FEATURE_VALUES, ids=repr)
def test_page_nudge_matches_the_page_nudge_hook(world, raw):
    import page_nudge as H
    _feature_env(world, "GNOMONKIT_PAGE_NUDGE", raw)
    assert world.reader().get("features.page_nudge").value is (not need(H, "_off")())


@pytest.mark.parametrize("raw", FEATURE_VALUES, ids=repr)
def test_browser_nudge_matches_the_browser_nudge_hook(world, raw):
    import browser_nudge as H
    _feature_env(world, "GNOMONKIT_BROWSER_NUDGE", raw)
    assert world.reader().get("features.browser_nudge").value is (not need(H, "_off")())


@pytest.mark.parametrize("name", sorted(P._FEATURE_OFF) + ["features.onboarding_offer"])
def test_every_feature_switch_reads_the_environment_name_and_nothing_else(world, name):
    p = K.BY_KEY[name]
    (world.home / "personal.toml").write_text("[features]\n%s = false\n" % p.name, encoding="utf-8")
    assert world.reader().get(name).value is True and world.reader().get(name).source == "default"


def test_the_onboarding_offer_is_off_for_any_value_of_the_inverted_name(world):
    for raw in ("1", "0", "x", " "):
        world.mp.setenv("GNOMONKIT_NO_ONBOARDING", raw)
        assert world.reader().get("features.onboarding_offer").value is False
    world.mp.delenv("GNOMONKIT_NO_ONBOARDING")
    assert world.reader().get("features.onboarding_offer").value is True


# The hooks below read their switch inline in main(); each is checked here against the words the source file uses,
# so a change to the hook's words fails this test even though there is no function to call.
INLINE_SWITCHES = {
    "features.carryover": ("core/hooks/compact_carryover.py", "GNOMONKIT_CARRYOVER"),
    "features.freshness": ("core/hooks/plugin_freshness.py", "GNOMONKIT_FRESHNESS"),
    "features.release_gap": ("core/hooks/release_gap.py", "GNOMONKIT_RELEASE_GAP"),
    "features.trust_auto": ("core/hooks/trust_autodiscover.py", "GNOMONKIT_TRUST_AUTO"),
    "features.session_names": ("interjector/hooks/ij_naming.py", "GNOMONKIT_SESSION_NAMES"),
}


@pytest.mark.parametrize("key", sorted(INLINE_SWITCHES))
def test_an_inline_switch_still_reads_its_name_the_way_the_reader_copies(key):
    rel, name = INLINE_SWITCHES[key]
    text = (ROOT / "plugins" / rel).read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if 'environ.get("%s"' % name in ln and ("in" in ln or "==" in ln))
    strip, offs = P._FEATURE_OFF[key]
    assert (".strip()" in line) is strip, line
    if key == "features.release_gap":
        assert '== "off"' in line and offs == ("off",), line
    elif key == "features.trust_auto":
        import ast
        m = next(n for n in ast.parse(text).body if isinstance(n, ast.Assign) and n.targets[0].id == "OFF")
        assert " in OFF" in line and offs == ast.literal_eval(m.value), line
    else:
        for w in offs:
            assert '"%s"' % w in line, (w, line)


# ---- the subscription schedule, against the effectiveness skill's loader ---------------------------------------
def _effectiveness():
    spec = importlib.util.spec_from_file_location("effectiveness_under_test",
                                                  CORE / "skills" / "effectiveness" / "effectiveness.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("effectiveness_under_test", mod)
    spec.loader.exec_module(mod)
    return mod


def _month():
    import time
    return time.strftime("%Y-%m", time.gmtime())


SCHEDULES = {
    "none": None,
    "one": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}],
    "two-in-order": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}, {"from": "2021-06", "plan": "beta", "monthly_usd": 40}],
    "unsorted": [{"from": "2021-06", "plan": "beta", "monthly_usd": 40}, {"from": "2020-01", "plan": "alpha", "monthly_usd": 20}],
    "bad-row-newest": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}, {"from": "2021-06", "plan": "beta", "monthly_usd": "free"}],
    "negative": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}, {"from": "2021-06", "plan": "beta", "monthly_usd": -5}],
    "bool-price": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}, {"from": "2021-06", "plan": "beta", "monthly_usd": True}],
    "bad-from": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}, {"from": "2021-13", "plan": "beta", "monthly_usd": 40}],
    "future-dated": [{"from": "2020-01", "plan": "alpha", "monthly_usd": 20}, {"from": "2999-01", "plan": "later", "monthly_usd": 99}],
    "only-future": [{"from": "2999-01", "plan": "later", "monthly_usd": 99}],
    "no-plan-name": [{"from": "2020-01", "monthly_usd": 20}],
    "zero-price": [{"from": "2020-01", "plan": "free", "monthly_usd": 0}],
    "not-a-list": {"from": "2020-01", "plan": "alpha", "monthly_usd": 20},
    "junk-rows": ["x", 3, None, {"from": "2020-01", "plan": "alpha", "monthly_usd": 20}],
}


def _real_plan(E, path):
    sub = E.load_subscription(path)
    return E.plan_for(_month(), sub["schedule"]) if sub["status"] == "ok" else None


@pytest.mark.parametrize("where", ["home", "option", "env", "option-beats-env"])
@pytest.mark.parametrize("name", sorted(SCHEDULES))
def test_the_plan_matches_the_effectiveness_loader(world, tmp_path, name, where):
    E = _effectiveness()
    body = SCHEDULES[name]
    other = tmp_path / "elsewhere.json"
    decoy = tmp_path / "decoy.json"
    decoy.write_text(json.dumps([{"from": "2020-01", "plan": "decoy", "monthly_usd": 1}]), encoding="utf-8")
    target = world.home / "subscription.json" if where == "home" else other
    if body is not None:
        target.write_text(json.dumps(body), encoding="utf-8")
    if where == "option":
        world.mp.setenv("CLAUDE_PLUGIN_OPTION_SUBSCRIPTION_FILE", str(other))
    elif where == "env":
        world.mp.setenv("GNOMONKIT_SUBSCRIPTION_FILE", str(other))
    elif where == "option-beats-env":
        world.mp.setenv("CLAUDE_PLUGIN_OPTION_SUBSCRIPTION_FILE", str(other))
        world.mp.setenv("GNOMONKIT_SUBSCRIPTION_FILE", str(decoy))
    assert E.subscription_file(world.home) == Path(os.path.expanduser(str(target)))
    row = _real_plan(E, E.subscription_file(world.home))
    r = world.reader()
    label, usd = r.get("plan.label"), r.get("plan.monthly_usd")
    if row is None:
        assert label.value is None and usd.value is None and not label.decided and not usd.decided
    else:
        assert label.value == row["plan"] and usd.value == row["monthly_usd"] and label.decided and usd.decided


def test_a_subscription_file_that_cannot_be_read_gives_no_plan_for_both_the_loader_and_the_reader(world):
    E = _effectiveness()
    (world.home / "subscription.json").write_text("{broken", encoding="utf-8")
    assert _real_plan(E, E.subscription_file(world.home)) is None
    r = world.reader()
    assert r.get("plan.label").value is None and r.get("plan.monthly_usd").value is None
    assert any("subscription.json" in x for x in r.check()["problems"])


def test_a_subscription_file_with_a_byte_order_mark_gives_no_plan_for_both_and_check_says_so(world):
    E = _effectiveness()
    body = json.dumps([{"from": "2020-01", "plan": "fixture", "monthly_usd": 20}])
    (world.home / "subscription.json").write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    assert _real_plan(E, E.subscription_file(world.home)) is None
    r = world.reader()
    assert r.get("plan.label").value is None and r.get("plan.monthly_usd").value is None
    assert any("byte-order mark" in x and "subscription.json" in x for x in r.check()["problems"])


@pytest.mark.parametrize("values", [{}, {"name": "alpha", "bill_day": 31}, {"monthly_usd": 12.5, "credit_usd": 0.0},
                                    {"name": "beta", "monthly_usd": 40.0, "bill_day": 1, "credit_usd": 40.0}])
def test_the_plan_keys_match_the_plan_status_file(world, values):
    import gk_planstatus as PS
    if values:
        PS.set_user(None, str(world.home), {"GNOMONKIT_HOME": str(world.home)}, **values)
    user = PS.read(str(world.home), {"GNOMONKIT_HOME": str(world.home)})["user"]
    r = world.reader()
    for key, field in (("plan.label", "name"), ("plan.monthly_usd", "monthly_usd"), ("plan.bill_day", "bill_day"),
                       ("plan.api_credit_usd", "credit_usd")):
        v = r.get(key)
        assert v.value == user.get(field) and v.decided == (user.get(field) is not None), (key, values)


# ---- edges: a source of only spaces, a profile that starts with a byte-order mark ------------------------------
@pytest.mark.parametrize("setup", ["env-spaces", "profile-spaces", "belugahome-spaces", "env-spaces-profile-set",
                                   "profile-spaces-belugahome-set", "all-set-env-wins"])
def test_the_beluga_folder_with_a_source_of_only_spaces_matches_the_backends_reader(world, setup):
    from interjector import backends as BK
    if setup in ("env-spaces", "env-spaces-profile-set"):
        world.mp.setenv("GNOMONKIT_DISPATCH_BELUGA_HOME", "   ")
    if setup in ("profile-spaces", "profile-spaces-belugahome-set"):
        (world.home / "personal.toml").write_text('[dispatch]\nbeluga_home = "   "\n', encoding="utf-8")
    if setup == "env-spaces-profile-set":
        (world.home / "personal.toml").write_text('[dispatch]\nbeluga_home = "/fixture/from-profile"\n', encoding="utf-8")
    if setup == "belugahome-spaces":
        world.mp.setenv("BELUGA_HOME", "   ")
    if setup == "profile-spaces-belugahome-set":
        world.mp.setenv("BELUGA_HOME", "/fixture/beluga-env")
    if setup == "all-set-env-wins":
        world.mp.setenv("GNOMONKIT_DISPATCH_BELUGA_HOME", " /fixture/dispatch ")
        world.mp.setenv("BELUGA_HOME", "/fixture/beluga-env")
    assert Path(os.path.expanduser(world.reader().get("dispatch.beluga_home").value)) == BK.beluga_home()


BOM = b"\xef\xbb\xbf"


def _bom_profile(world, text):
    (world.home / "personal.toml").write_bytes(BOM + text.encode("utf-8"))


def test_the_naming_templates_of_a_profile_that_starts_with_a_byte_order_mark_match_the_naming_scheme(world):
    import ij_naming as N
    _bom_profile(world, '[naming]\nprimary = "{repo}-p-{task}"\nsub = "{repo}-s-{task}"\nprefix = "px"\n')
    s = N.scheme()
    r = world.reader()
    assert r.get("naming.primary").value == s.primary
    assert r.get("naming.sub").value == s.sub
    assert r.get("naming.prefix").value == s.prefix


@pytest.mark.parametrize("skey", ["communication.reply_length", "dispatch.sub_model", "dispatch.auto_stop"])
def test_a_setting_in_a_profile_that_starts_with_a_byte_order_mark_matches_its_reader(world, skey):
    p = K.BY_KEY[MOVED.get(skey, skey)]
    v = probe(p)
    table, name = skey.split(".", 1)
    _bom_profile(world, "[%s]\n%s = %s\n" % (table, name, toml_value(v)))
    if table == "dispatch":
        real = _roles().setting(name)
    else:
        real, _src = C.setting(skey)
    want = P.normalise(p, real)[0] if real is not None else None
    assert same(world.reader().get(p.key).value, want), (skey, want)
    assert same(world.reader().get(p.key).value, P.normalise(p, p.default)[0]), "a mark makes the profile unreadable: the default"


def test_the_readers_that_allow_a_byte_order_mark_still_read_it(world, tmp_path):
    import gk_blocks as B
    folder = _folder(tmp_path, "root-in-a-bom-profile")
    _bom_profile(world, '[projects]\nroot = %s\n[blocks]\nheredoc = "off"\n' % json.dumps(str(folder)))
    assert Path(world.reader().get("projects.root").value) == Path(_grants().default_root())
    assert world.reader().get("blocks.heredoc").value == B.level("heredoc") == "off"


def test_check_names_a_byte_order_mark(world):
    _bom_profile(world, '[communication]\nreply_length = "short"\n')
    assert any("byte-order mark" in x for x in world.reader().check()["problems"])


# ---- the GitHub pace's waits, against gk_ghpace.settings ------------------------------------------------------
PACE_WAITS = {"github.pace_max_wait": ("max_wait", "GNOMONKIT_GH_PACE_MAX_WAIT"),
              "github.pace_priority_max_wait": ("priority_max_wait", "GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT"),
              "github.read_cache_seconds": ("read_cache_seconds", "GNOMONKIT_GH_CACHE_SECONDS"),
              "github.list_cache_seconds": ("list_cache_seconds", "GNOMONKIT_GH_LIST_CACHE_SECONDS"),
              "github.stable_cache_seconds": ("stable_cache_seconds", "GNOMONKIT_GH_STABLE_CACHE_SECONDS")}


@pytest.mark.parametrize("where", ["default", "profile", "env", "env-beats-profile"])
@pytest.mark.parametrize("key", sorted(PACE_WAITS))
def test_the_pace_waits_match_the_pace(world, key, where):
    import gk_ghpace as G
    name, env = PACE_WAITS[key]
    if where in ("profile", "env-beats-profile"):
        set_profile(world, key, 123)
    if where in ("env", "env-beats-profile"):
        world.mp.setenv(env, "45")
    got = world.reader().get(key).value
    assert float(got) == need(G, "settings")()[name], (key, where, got)


# ---- start pacing, against gk_startpace.setting ------------------------------------------------------------
START_PACE = ("dispatch.start_gap_seconds", "dispatch.start_burst_count", "dispatch.start_burst_minutes",
              "dispatch.start_reserve_gb")


@pytest.mark.parametrize("where", ["default", "profile", "env", "env-beats-profile"])
@pytest.mark.parametrize("key", START_PACE)
def test_the_start_pacing_settings_match_the_pacing(world, key, where):
    import gk_startpace as SPACE
    name = key.split(".", 1)[1]
    if where in ("profile", "env-beats-profile"):
        set_profile(world, key, 7)
    if where in ("env", "env-beats-profile"):
        world.mp.setenv("GNOMONKIT_DISPATCH_" + name.upper(), "5")
    got = world.reader().get(key).value
    assert float(got) == need(SPACE, "setting")(name), (key, where, got)


# ---- the ledger: which keys have a parity test, which have none ----------------------------------------------
PARITY = (set(MOVED.get(k, k) for k in SCHEMA_KEYS) | set(ROLE_KEYS)
          | {"autonomy.limit_orders", "dispatch.max_sessions", "dispatch.alert_command", "dispatch.backends",
             "dispatch.beluga_home", "dispatch.hosts", "projects.root", "machine.kind", "memory.history", "memory.lessons",
             "naming.primary", "naming.sub", "naming.prefix", "context.auto_handoff", "plan.label",
             "plan.monthly_usd", "plan.bill_day", "plan.api_credit_usd", "features.owner_queue", "features.mcp_autostart", "features.page_nudge",
             "features.browser_nudge"}
          | set(BLOCK_IDS) | set(PACE_WAITS) | set(START_PACE))
LATER = {p.key for p in K.PREFS if p.later}
UNVERIFIED = {
    # no function to call: the switch is read inline in the hook's main(); test_an_inline_switch_still_reads_its_name
    # checks the words against the hook's source line instead
    "features.carryover": "inline env toggle in the carryover hook's main()",
    "features.freshness": "inline env toggle in the freshness hook's main()",
    "features.release_gap": "inline env toggle ('off' only, not stripped) in release_gap's main()",
    "features.trust_auto": "inline env toggle in the trust hook (two places)",
    "features.session_names": "inline env toggle in ij_naming.decide, which returns nothing for other reasons too",
    "features.onboarding_offer": "inline, inverted env toggle in session_profile (any value, as given)",
    "machine.shell": "machine.toml field read by the shell hint only; no single reader",
}


def test_every_catalogue_key_is_in_exactly_one_group():
    keys = {p.key for p in K.PREFS}
    groups = {"parity": PARITY, "later": LATER, "unverified": set(UNVERIFIED)}
    for a in groups:
        for b in groups:
            if a < b:
                assert not (groups[a] & groups[b]), (a, b, sorted(groups[a] & groups[b]))
    uncovered = keys - PARITY - LATER - set(UNVERIFIED)
    assert not uncovered, sorted(uncovered)
    assert not (set(UNVERIFIED) - keys), sorted(set(UNVERIFIED) - keys)


def test_the_parity_counts_the_pull_request_reports():
    keys = {p.key for p in K.PREFS}
    print("keys %d: parity %d, later %d (no component reads them yet), unverified %d"
          % (len(keys), len(PARITY & keys), len(LATER), len(UNVERIFIED)))
    assert len(PARITY & keys) + len(LATER) + len(UNVERIFIED) == len(keys)
