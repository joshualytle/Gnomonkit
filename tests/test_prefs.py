"""Preferences, build part 1: the catalogue, the read-only reader and `gnomonkit pref`.

Synthetic data only: made-up profiles under pytest's tmp_path, an explicit environment dict instead of the
real one, and private-looking strings built from fragments.
"""
import ast
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_prefs as P  # noqa: E402
import gk_prefs_catalogue as K  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402

ALL_KEYS = [p.key for p in K.PREFS]


def tup(v):
    return tuple(v) if isinstance(v, list) else v


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "gk"
    h.mkdir()
    return h


def reader(home, env=None, **kw):
    return P.Reader(home=str(home), env=dict(env or {}), **kw)


def write(path, text):
    Path(path).write_text(text, encoding="utf-8")
    return path


# ---- the catalogue --------------------------------------------------------------------------------------
def test_the_catalogue_is_sound_and_has_every_entry_once():
    assert K.problems() == []
    assert len(ALL_KEYS) == len(set(ALL_KEYS))
    assert len(K.PREFS) == 265      # the branch limit, the sub Remote Control setting, the plan's bill day and included API credit (plan status file), the per-session cap on rule notes for tool calls, the four session-throttle settings, the GPU-command list, the shared GitHub read cache age, the GitHub list and stable answer ages, the heavy-slot setting, the four virtual machine CPU settings, the restart window, and the five start-pacing settings, the four memory-burst record settings, the three web search settings, the orchestrator budget and the nine scripted-orchestration settings, the work-log setting, the three sign-in watch settings, the folder permissions monitor switch, and the design's 142, plus the one backend folder the dispatch reader also takes, the seven memory watch settings, the nineteen game-mode settings the game-mode guard the six answer ingestion settings, the three health check settings, the three primary-context settings, the four stop-enforcement settings, the three keep-working settings, the two wake-digest settings, and the two activity-journal settings, plus the three start-pass settings, and the two GitHub pace waits, and the budget auto-raise cap, and the three hosted CI settings, and the turn-end reminder interval, and the poll's route command, and the five wake-class and watcher settings, and the five secretary settings
    assert len(K.STORES) == 8


def _module_files():
    found = {}
    for plugin in ("core", "interjector", "portal", "supply-chain"):
        for path in (ROOT / "plugins" / plugin).rglob("*.py"):
            if "node_modules" in path.parts:
                continue
            found.setdefault("%s:%s" % (plugin, path.stem), path)
    return found


MODULES = _module_files()


@pytest.mark.parametrize("key", ALL_KEYS)
def test_every_enforcing_component_exists(key):
    for name in K.BY_KEY[key].enforced_in:
        assert name in MODULES, "%s: %s names no module" % (key, name)


def test_a_store_names_components_that_exist():
    for s in K.STORES:
        for name in s.enforced_in:
            assert name in MODULES, "%s: %s names no module" % (s.name, name)


def test_the_stores_are_the_files_the_grants_guard_protects():
    guarded = (CORE / "hooks" / "grants_guard.py").read_text(encoding="utf-8")
    for s in K.STORES:
        if s.file != "trust/state.json":       # folder trust is Claude Code's own file, guarded by name elsewhere
            assert s.file in guarded.replace("\\.", "."), s.file


def test_an_entry_nothing_enforces_is_refused_unless_a_later_part_brings_it(monkeypatch):
    bare = K.Pref("demo.thing", "bool", default=True, ask="A question?")
    monkeypatch.setattr(K, "PREFS", K.PREFS + (bare,))
    assert any("demo.thing: nothing enforces it" in x for x in K.problems())
    later = K.Pref("demo.thing", "bool", default=True, ask="A question?", later=4)
    monkeypatch.setattr(K, "PREFS", K.PREFS[:-1] + (later,))
    assert K.problems() == []
    bad = K.Pref("demo.thing", "bool", default=True, ask="A question?", later=1)
    monkeypatch.setattr(K, "PREFS", K.PREFS[:-1] + (bad,))
    assert any("later must be a build part" in x for x in K.problems())


def test_keys_that_arrive_later_say_which_part():
    later = {p.key: p.later for p in K.PREFS if p.later}
    assert later["quiet.hours"] == 6 and later["safety.guard_unsure"] == 8
    assert all(2 <= n <= 8 for n in later.values())
    assert {p.key for p in K.PREFS if p.status == "new"} == set(later)


def test_quiet_hours_are_an_order_not_a_said():
    assert K.BY_KEY["quiet.hours"].tier == "order" and K.BY_KEY["quiet.groups"].tier == "order"
    assert {p.key for p in K.PREFS if p.tier == "said"}.isdisjoint({"quiet.hours", "quiet.groups"})


def test_a_user_tier_choice_says_which_way_is_stricter():
    for p in K.PREFS:
        if p.tier == "user" and p.kind in ("choice", "bool", "int", "number"):
            assert p.stricter is not None, p.key


# ---- defaults equal today's ----------------------------------------------------------------------------
MOVED_FROM_SCHEMA = {"dispatch.paused_projects": "projects.paused"}
DROPPED_FROM_SCHEMA = {"acknowledged.disclaimer", "delivery.ci_runner_projects"}


def test_every_schema_key_is_in_the_catalogue_with_the_schema_default():
    seen = 0
    for s in C.SCHEMA:
        if s.key in DROPPED_FROM_SCHEMA:
            assert s.key not in K.BY_KEY
            continue
        p = K.BY_KEY[MOVED_FROM_SCHEMA.get(s.key, s.key)]
        assert tup(s.default) == p.default, s.key
        assert tuple(s.choices) == p.choices or (s.key == "machine.shell" and p.choices == ()), s.key
        # projects.root: the schema has no option name, but cleanup, reconcile and the grants guard read
        # CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT, so the catalogue lists it (the one allowed difference).
        assert (s.option or None) == p.option or (s.key, p.option) == ("projects.root", "PROJECTS_ROOT"), s.key
        assert s.store == p.store, s.key
        seen += 1
    assert seen == len(C.SCHEMA) - len(DROPPED_FROM_SCHEMA)


def _literal(path, name):
    for node in ast.parse(Path(path).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("%s not found in %s" % (name, path))


def _as_list(v):
    return tuple(x.strip() for x in v.split(",") if x.strip()) if isinstance(v, str) else v


def test_the_moved_dispatch_keys_keep_the_default_the_code_uses_today():
    today = _literal(IJ / "interjector" / "roles.py", "DEFAULTS")
    checked = set()
    for name, value in today.items():
        if name in ("revive", "turn_end_nudge", "board_token", "paused_projects"):
            continue
        p = K.BY_KEY["dispatch." + name]
        want = _as_list(value) if p.kind == "list" else value
        assert p.default == want, name
        checked.add(name)
    assert today["revive"] is True and K.BY_KEY["autonomy.revive"].default is True
    assert today["turn_end_nudge"] is True and K.BY_KEY["blocks.turn_end_nudge"].default == "keep"
    assert _as_list(today["paused_projects"]) == K.BY_KEY["projects.paused"].default == ()
    assert today["board_token"] == "" and "dispatch.board_token" not in K.BY_KEY
    assert {"auto_stop", "plan_cap", "keep_branches", "primary_effort"} <= checked


def test_the_other_defaults_match_the_code_that_has_them_today():
    naming = IJ / "hooks" / "ij_naming.py"
    assert K.BY_KEY["naming.primary"].default == _literal(naming, "DEFAULT_PRIMARY")
    assert K.BY_KEY["naming.sub"].default == _literal(naming, "DEFAULT_SUB")
    assert K.BY_KEY["naming.prefix"].default == ""
    dispatch = (IJ / "skills" / "session-dispatch" / "dispatch.py").read_text(encoding="utf-8")
    assert K.BY_KEY["dispatch.max_sessions"].default == int(re.search(r"^DEFAULT_MAX = (\d+)", dispatch, re.M).group(1))
    assert K.BY_KEY["usage.warn_at_pct"].default == round(_literal(CORE / "hooks" / "gk_usage.py", "WARN_AT") * 100)
    assert K.BY_KEY["autonomy.limit_orders"].default is True       # usage-orders.json's own default is on


def test_the_limit_orders_switch_is_on_when_nothing_is_set(home, monkeypatch):
    import gk_usage
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    assert gk_usage.orders()["on"] is True


# ---- the generated test for every key ------------------------------------------------------------------
@pytest.mark.parametrize("key", ALL_KEYS)
def test_an_empty_profile_gives_the_default_and_decided_is_false(key, home):
    v = reader(home).get(key)
    p = K.BY_KEY[key]
    assert v.source == "default" and v.decided is False
    assert v.set_by is None and v.set_at is None and v.problem is None
    assert v.value == (tup(p.default) if p.default is not None else None)
    sentence = reader(home).explain(key)
    assert sentence.startswith("You have not decided this; the default is ")
    assert sentence.endswith("Change it on the board (Preferences, %s) or tell me." % K.GROUP_TITLES[p.group].split(":")[0])


def test_explain_names_the_default_in_words(home):
    r = reader(home)
    assert r.explain("communication.reply_length") == (
        "You have not decided this; the default is normal. Change it on the board (Preferences, Basics) or tell me.")
    assert "default is on." in r.explain("autonomy.revive")
    assert "default is none." in r.explain("quiet.hours")
    assert r.explain("nope.nothing") == "nope.nothing is not a preference Gnomonkit knows."


def test_a_value_in_the_profile_is_decided_and_dated(home):
    prof = write(home / "personal.toml", '[communication]\nreply_length = "short"\n')
    v = reader(home).get("communication.reply_length")
    assert (v.value, v.source, v.set_by, v.decided) == ("short", "imported", "imported", True)
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", v.set_at)
    assert reader(home).explain("communication.reply_length").startswith("You set this to short on ")
    assert reader(home).get("communication.decisions").decided is False      # the neighbour is untouched
    assert prof.exists()


def test_a_value_equal_to_the_default_still_counts_as_decided(home):
    write(home / "personal.toml", '[communication]\nreply_length = "normal"\n')
    assert reader(home).get("communication.reply_length").decided is True


def test_a_value_that_does_not_fit_is_ignored_and_reported(home):
    write(home / "personal.toml", '[communication]\nreply_length = "huge"\n[queue]\nheavy_slots = "many"\n')
    r = reader(home)
    v = r.get("communication.reply_length")
    assert v.value == "normal" and v.decided is False and "not one of: short, normal, detailed" in v.problem
    assert any("queue.heavy_slots" in x and "not a number" in x for x in r.check()["problems"])


def test_lists_and_the_comma_string_form_read_alike(home):
    write(home / "personal.toml", '[dispatch]\npaused_projects = "alpha, beta"\n[safety]\nalways_confirm = ["one", "two"]\n')
    r = reader(home)
    assert r.get("projects.paused").value == ("alpha", "beta")
    assert r.get("safety.always_confirm").value == ("one", "two")
    write(home / "personal.toml", '[dispatch]\npaused_projects = ["alpha", "beta"]\n')
    assert reader(home).get("projects.paused").value == ("alpha", "beta")


def test_the_machine_profile_and_the_subscription_file_are_read(home):
    write(home / "machine.toml", 'kind = "personal"\nshell = "bash"\n')
    write(home / "subscription.json", json.dumps([{"from": "2026-01", "plan": "old", "monthly_usd": 1},
                                                 {"from": "2026-03", "plan": "newest", "monthly_usd": 20}]))
    r = reader(home)
    assert r.get("machine.kind").value == "personal" and r.get("machine.shell").value == "bash"
    assert r.get("plan.label").value == "newest" and r.get("plan.monthly_usd").value == 20
    assert r.get("plan.label").decided is True


def test_the_limit_orders_switch_file_is_read_as_the_real_writer_shapes_it(home):
    # usage.py writes {on, project, seen}; any readable file counts as set, and only `on: true` is on.
    write(home / "usage-orders.json", json.dumps({"on": False, "project": "demo", "seen": 3}))
    v = reader(home).get("autonomy.limit_orders")
    assert (v.value, v.decided) == (False, True)
    write(home / "usage-orders.json", json.dumps({"on": True, "project": "demo", "seen": 3}))
    v = reader(home).get("autonomy.limit_orders")
    assert (v.value, v.decided) == (True, True)
    write(home / "usage-orders.json", json.dumps({"project": "demo", "seen": 3}))       # no `on`: not on
    assert reader(home).get("autonomy.limit_orders").value is False


def test_an_unreadable_limit_orders_file_is_off(home):
    write(home / "usage-orders.json", "{not json")
    assert reader(home).get("autonomy.limit_orders").value is False


def test_the_older_turn_end_switch_folds_into_the_guard_level(home):
    write(home / "personal.toml", "[dispatch]\nturn_end_nudge = false\nrevive = false\n")
    r = reader(home)
    assert r.get("blocks.turn_end_nudge").value == "off" and r.get("blocks.turn_end_nudge").decided
    assert r.get("autonomy.revive").value is False
    folded = set(r.migrate_report()["folded"])
    assert "dispatch.turn_end_nudge -> blocks.turn_end_nudge" in folded, folded
    assert "dispatch.revive -> autonomy.revive" in folded, folded


# ---- overrides ------------------------------------------------------------------------------------------
def test_a_plugin_option_wins_over_the_profile_for_an_order_key(home):
    write(home / "personal.toml", "[context]\ncontext_budget = 100000\n")
    v = reader(home, {"GNOMONKIT_CONTEXT_BUDGET": "300000"}).get("context.context_budget")
    assert (v.value, v.source, v.decided) == (300000, "override:GNOMONKIT_CONTEXT_BUDGET", True)
    v = reader(home, {"GNOMONKIT_CONTEXT_BUDGET": "300000", "CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET": "400000"}
               ).get("context.context_budget")
    assert v.value == 400000 and v.source == "override:CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET"


def test_a_looser_user_tier_override_is_the_value_in_use_and_is_reported_separately(home):
    # Part 1 only reads: the value is what the component uses today, a later part's rule is a separate field.
    key = "dispatch.max_sessions"
    assert reader(home, {"GNOMONKIT_DISPATCH_MAX": "4"}, restricted=False).get(key).value == 4
    r = reader(home, {"GNOMONKIT_DISPATCH_MAX": "20"}, restricted=False)
    v = r.get(key)
    assert v.value == 20 and v.source == "override:GNOMONKIT_DISPATCH_MAX"
    assert v.looser and "will be ignored once the readers move" in v.looser
    assert any("looser than 8" in x for x in r.check()["looser"])
    assert r.check()["ok"] is False
    assert reader(home, {"GNOMONKIT_DISPATCH_MAX": "0"}, restricted=False).get(key).value == 0    # 0 is no cap
    # the person's reading has no profile value, so the profile's 3 does not lower the override
    write(home / "personal.toml", "[dispatch]\nmax_sessions = 3\n")
    v = reader(home, {"GNOMONKIT_DISPATCH_MAX": "5"}, restricted=False).get(key)
    assert v.value == 5 and v.looser


def test_the_environment_wins_for_the_beluga_home_and_the_backend_lists(home):
    r = reader(home, {"GNOMONKIT_DISPATCH_BELUGA_HOME": "/somewhere"})
    assert r.get("dispatch.beluga_home").value == "/somewhere"
    assert r.get("dispatch.beluga_home").source.startswith("override:")
    write(home / "personal.toml", '[dispatch]\nhosts = ["profile-host"]\nbackends = ["beluga"]\n')
    r = reader(home, {"GNOMONKIT_DISPATCH_HOSTS": '["env-host"]', "GNOMONKIT_DISPATCH_BACKENDS": "[]"})
    assert r.get("dispatch.hosts").value == ("env-host",)
    assert r.get("dispatch.backends").value == ()
    # an override that drops a stored entry is reported as looser, and still is the value in use
    assert any(x.startswith("dispatch.backends:") for x in r.check()["looser"])


def test_a_superset_override_may_add_to_the_always_confirm_list(home):
    write(home / "personal.toml", '[safety]\nalways_confirm = ["one"]\n')
    p = K.BY_KEY["safety.always_confirm"]
    assert P._as_strict_or_looser(p, ("one", "two"), ("one",))
    assert not P._as_strict_or_looser(p, (), ("one",))


def test_an_override_that_does_not_fit_is_reported_and_skipped(home):
    r = reader(home, {"GNOMONKIT_CONTEXT_BUDGET": "lots"})
    assert r.get("context.context_budget").value == 250000
    assert any("GNOMONKIT_CONTEXT_BUDGET" in x for x in r.check()["problems"])


def test_the_inverted_environment_name_switches_the_offer_off(home):
    assert reader(home).get("features.onboarding_offer").value is True
    v = reader(home, {"GNOMONKIT_NO_ONBOARDING": "1"}).get("features.onboarding_offer")
    assert v.value is False and v.decided
    assert reader(home, {"GNOMONKIT_PAGE_NUDGE": "off"}).get("features.page_nudge").value is False


# ---- broken files, unknown keys ---------------------------------------------------------------------------
def test_a_broken_profile_gives_defaults_and_a_reported_problem_never_a_raise(home):
    write(home / "personal.toml", "[communication\nreply_length = = =\n")
    r = reader(home)
    v = r.get("communication.reply_length")
    assert v.value == "normal" and v.decided is False and "cannot parse" in v.problem
    res = r.check()
    assert res["ok"] is False and any("cannot parse" in x for x in res["problems"])
    assert r.explain("communication.reply_length").startswith("You have not decided this")
    assert r.migrate_report()["import"] == []


def test_a_profile_that_is_a_folder_or_not_utf8_is_a_problem_too(home, tmp_path):
    folder = tmp_path / "isfolder"
    folder.mkdir()
    assert any("cannot read" in x for x in reader(home, profile=str(folder)).check()["problems"])
    bad = tmp_path / "bad.toml"
    bad.write_bytes(b"\xff\xfe\x00bad")
    r = reader(home, profile=str(bad))
    assert r.get("communication.reply_length").value == "normal" and r.check()["problems"]


def test_a_broken_file_gives_the_strictest_value_for_a_guard_never_the_loosest(home, monkeypatch):
    loose = K.Pref("blocks.demo", "choice", default="off", choices=("keep", "off"), tier="user", stricter=("keep", "off"),
                   ask="A guard?", enforced_in=("core:gk_blocks",))
    monkeypatch.setattr(K, "BY_KEY", dict(K.BY_KEY, **{"blocks.demo": loose}))
    write(home / "personal.toml", "this is not toml [[[")
    v = reader(home).get("blocks.demo")
    assert v.value == "keep" and v.problem
    assert reader(home).get("blocks.interlock").value == "keep"
    # a readable file with no value still gives the default
    write(home / "personal.toml", "[communication]\nreply_length = \"short\"\n")
    assert reader(home).get("blocks.demo").value == "off"


def test_unknown_keys_are_reported_not_dropped(home):
    write(home / "personal.toml", '[bogus]\nthing = 1\n[dispatch]\nzzz = 2\nhosts = []\nboard_token = "x"\n'
                                   '[communication]\nreply_length = "short"\nmystery = true\ntoplevel = 1\n')
    res = reader(home).check()
    assert res["unknown"] == ["bogus.thing", "communication.mystery", "communication.toplevel", "dispatch.zzz"]
    assert res["ok"] is False


def test_the_keys_the_design_folds_or_leaves_out_are_not_unknown(home):
    write(home / "personal.toml", '[acknowledged]\ndisclaimer = "1"\n[delivery]\nci_runner_projects = "a"\n'
                                   '[dispatch]\nboard_token = "tokenvalue-aaaaaaaaaaaaaaaaaaaa"\nturn_end_nudge = false\n')
    r = reader(home)
    assert r.check()["unknown"] == []
    assert {x["key"] for x in r.migrate_report()["left_out"]} == {"acknowledged.disclaimer", "delivery.ci_runner_projects",
                                                                "dispatch.board_token"}


def test_a_clean_setup_checks_ok(home):
    write(home / "personal.toml", '[communication]\nreply_length = "short"\n')
    res = reader(home).check()
    assert res["ok"] is True and res["problems"] == [] and res["unknown"] == [] and res["looser"] == []


def test_an_unknown_key_is_not_a_preference(home):
    v = reader(home).get("no.such.key")
    assert v.source == "unknown" and v.decided is False and v.problem == "not a preference"


# ---- migration, as a dry run ---------------------------------------------------------------------------------
def _tree(home):
    return {str(p.relative_to(home)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(home.rglob("*")) if p.is_file()}


def test_the_migration_dry_run_reports_and_writes_nothing(home):
    write(home / "personal.toml",
          '[communication]\nreply_length = "short"\nmystery = 1\n[blocks]\ninterlock = "off"\n[dispatch]\n'
          'paused_projects = "alpha"\nboard_token = "tokenvalue-aaaaaaaaaaaaaaaaaaaa"\n')
    write(home / "machine.toml", 'kind = "work"\n')
    before = _tree(home)
    rep = P.migrate_report(home=str(home), env={})
    assert _tree(home) == before and rep["writes"] == 0
    rows = {r["key"]: r for r in rep["import"]}
    assert rows["communication.reply_length"]["value"] == "short" and rows["communication.reply_length"]["differs_from_default"]
    assert rows["projects.paused"]["from"] == "dispatch.paused_projects" and "dispatch.paused_projects -> projects.paused" in rep["folded"]
    assert rows["machine.kind"]["file"].endswith("machine.toml")
    assert rep["looser_user_values"] == ["blocks.interlock"]
    assert rep["unknown"] == ["communication.mystery"]
    assert [x["key"] for x in rep["left_out"]] == ["dispatch.board_token"]
    assert rep["problems"] == []


def test_the_dry_run_on_a_broken_file_reports_a_problem_and_imports_nothing(home):
    write(home / "personal.toml", "[[[")
    rep = P.migrate_report(home=str(home), env={})
    assert rep["import"] == [] and rep["problems"] and rep["writes"] == 0


# ---- where the profile is, on every system ------------------------------------------------------------------
def test_the_profile_is_found_in_the_documented_order(home, tmp_path):
    env = {}
    assert P.profile_path(env, str(home)) == (os.path.join(str(home), "personal.toml"), "default location")
    env["GNOMONKIT_PERSONAL_PROFILE"] = "/envname/personal.toml"
    assert P.profile_path(env, str(home))[0] == "/envname/personal.toml"
    (home / "onboarding.json").write_text(json.dumps({"profile_option": "/recorded/personal.toml"}), encoding="utf-8")
    assert P.profile_path(env, str(home))[0] == "/recorded/personal.toml"
    env["CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE"] = "/option/personal.toml"
    assert P.profile_path(env, str(home))[0] == "/option/personal.toml"


@pytest.mark.parametrize("raw", ["C:/Users/" + "example" + "/overlay/personal.toml",
                                 "C:" + "\\" + "Users" + "\\" + "example" + "\\" + "personal.toml",
                                 "/Users/" + "example" + "/overlay/personal.toml",
                                 "/home/" + "example" + "/overlay/personal.toml",
                                 "//server/share/personal.toml"])
def test_path_forms_for_windows_macos_and_linux_pass_through_unchanged(raw, home):
    assert P.profile_path({"GNOMONKIT_PERSONAL_PROFILE": raw}, str(home))[0] == raw


def test_a_home_marker_expands_and_gnomonkit_home_moves_the_folder(tmp_path, monkeypatch):
    fake = tmp_path / "fakehome"
    monkeypatch.setenv("HOME", str(fake))
    monkeypatch.setenv("USERPROFILE", str(fake))
    got = P.profile_path({"GNOMONKIT_PERSONAL_PROFILE": "~/x/personal.toml"}, "h")[0]
    assert os.path.normpath(got) == os.path.normpath(os.path.join(str(fake), "x", "personal.toml"))
    assert P.gnomonkit_home({"GNOMONKIT_HOME": str(tmp_path / "elsewhere")}) == str((tmp_path / "elsewhere").resolve()) \
        or P.gnomonkit_home({"GNOMONKIT_HOME": str(tmp_path / "elsewhere")}) == os.path.abspath(str(tmp_path / "elsewhere"))
    assert P.gnomonkit_home({}).endswith(".gnomonkit")


def test_the_fallback_reader_used_below_python_311_agrees_with_tomllib(home, monkeypatch):
    text = ('[communication]\nreply_length = "short"\n[context]\ncontext_budget = 123456\n[alerts]\nissues_only = true\n'
            '[dispatch]\nlimit_hold_margin = 7.5\npaused_projects = ["a", "b"]\nkeep_branches = "main,dev"\n'
            '[naming]\nprefix = "ab"\n')
    write(home / "personal.toml", text)
    first = {v.key: (v.value, v.source) for v in reader(home).snapshot()}
    monkeypatch.setattr(P, "_parse_toml", P._fallback_parse)
    second = {v.key: (v.value, v.source) for v in reader(home).snapshot()}
    assert first == second
    assert second["dispatch.limit_hold_margin"][0] == 7.5 and second["projects.paused"][0] == ("a", "b")


def test_the_narrow_reader_never_crashes_the_reader(home, monkeypatch):
    def boom(text):
        raise ValueError("multi-line strings need Python 3.11+")
    monkeypatch.setattr(P, "_parse_toml", boom)
    write(home / "personal.toml", "[communication]\nreply_length = \"short\"\n")
    r = reader(home)
    assert r.get("communication.reply_length").value == "normal"
    assert any("cannot parse" in x for x in r.check()["problems"])


def test_the_reader_never_raises_on_odd_input(home, monkeypatch):
    def boom(self, key):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(P.Reader, "_get", boom)
    v = reader(home).get("communication.reply_length")
    assert v.value == "normal" and "could not read" in v.problem


# ---- one module, two copies --------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["gk_prefs.py", "gk_prefs_catalogue.py"])
def test_core_and_interjector_ship_the_same_module(name):
    assert (CORE / "hooks" / name).read_bytes() == (IJ / "hooks" / name).read_bytes(), \
        "plugins/interjector/hooks/%s must be a byte-identical copy of core's" % name


def test_the_interjector_copy_imports_with_only_its_own_folder(tmp_path):
    import subprocess
    out = subprocess.run([sys.executable, "-I", "-c",
                          "import sys; sys.path.insert(0, %r); import gk_prefs as P; print(P.Reader(home=%r, env={}).get('autonomy.revive').value)"
                          % (str(IJ / "hooks"), str(tmp_path))], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "True", out.stderr


# ---- gnomonkit pref --------------------------------------------------------------------------------------------
@pytest.fixture
def cli_env(home, monkeypatch):
    for k in list(os.environ):
        if k.startswith("CLAUDE_PLUGIN_OPTION_") or k.startswith("GNOMONKIT_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    C._CACHE.clear()
    return home


def run(capsys, *argv):
    rc = gnomonkit.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def test_pref_show_lists_everything_and_says_what_is_decided(cli_env, capsys):
    write(cli_env / "personal.toml", '[communication]\nreply_length = "short"\n')
    rc, out, _ = run(capsys, "pref", "show", "--json")
    rows = json.loads(out)
    assert rc == 0 and len(rows) == len(K.PREFS)
    assert {r["key"] for r in rows if r["decided"]} == {"communication.reply_length"}
    rc, out, _ = run(capsys, "pref", "show", "--decided")
    assert rc == 0 and "communication.reply_length" in out and "communication.decisions" not in out
    rc, out, _ = run(capsys, "pref", "show", "--group", "basics", "--undecided")
    assert "communication.decisions" in out and "communication.reply_length" not in out


def test_pref_show_one_key_explains_it(cli_env, capsys):
    rc, out, _ = run(capsys, "pref", "show", "autonomy.revive")
    assert rc == 0 and "You have not decided this; the default is on." in out
    rc, _, err = run(capsys, "pref", "show", "no.such")
    assert rc == 2 and "unknown preference" in err


def test_pref_check_exits_one_on_a_finding_and_zero_when_clean(cli_env, capsys):
    rc, out, _ = run(capsys, "pref", "check")
    assert rc == 0 and "Nothing to report." in out
    write(cli_env / "personal.toml", "[mystery]\nkey = 1\n")
    rc, out, _ = run(capsys, "pref", "check")
    assert rc == 1 and "mystery.key" in out
    rc, out, _ = run(capsys, "pref", "check", "--json")
    assert rc == 1 and json.loads(out)["unknown"] == ["mystery.key"]


def test_pref_migrate_prints_the_plan_and_changes_nothing(cli_env, capsys):
    write(cli_env / "personal.toml", '[communication]\nreply_length = "short"\n[dispatch]\nturn_end_nudge = false\n')
    before = _tree(cli_env)
    rc, out, _ = run(capsys, "pref", "migrate")
    assert rc == 0 and "Dry run: nothing is written." in out and "communication.reply_length" in out
    assert "dispatch.turn_end_nudge -> blocks.turn_end_nudge" in out
    assert _tree(cli_env) == before
    rc, out, _ = run(capsys, "pref", "migrate", "--json")
    assert json.loads(out)["writes"] == 0


def test_pref_has_no_write_path():
    import gnomonkit_cmds.pref as cmd
    src = Path(cmd.__file__).read_text(encoding="utf-8")
    for needle in ("atomic_write", "os.replace", ".write(", "open(", "set_defaults(func=cmd_set"):
        assert needle not in src.replace("def register", ""), needle
    gk = (CORE / "hooks" / "gk_prefs.py").read_text(encoding="utf-8")
    assert "atomic_write" not in gk and "os.replace" not in gk and "'w'" not in gk and '"w"' not in gk


def test_pref_coverage_markdown_has_a_row_per_preference(cli_env, capsys):
    rc, out, _ = run(capsys, "pref", "coverage", "--markdown")
    rows = [x for x in out.splitlines() if x.startswith("| `")]
    assert rc == 0 and len(rows) == len(K.PREFS)
    assert any("arrives in part 6" in x for x in rows)


# ---- masking: a value that can carry a credential is never printed -------------------------------------------
def _secret():
    return "".join(["gh", "p_", "A1b2C3d4E5f6G7h8I9j0", "K1l2M3n4O5p6"])        # built from fragments, synthetic


def test_a_sensitive_key_shows_hidden_and_a_secret_looking_text_is_masked(home):
    secret = _secret()
    assert P.sensitive("dispatch.alert_command") and P.sensitive("dispatch.hosts")
    assert P.display_text("dispatch.alert_command", ("notify", "--token", secret)) == P.HIDDEN
    assert secret not in P.mask_text("token is " + secret)
    assert secret not in P.display_text("communication.reply_length", "x " + secret)
    url = "".join(["https://", "user:", "pw-fragment", "@", "example.invalid/path?", "key=", "abc123"])
    assert "pw-fragment" not in P.mask_text(url) and "abc123" not in P.mask_text(url)


def test_the_bad_override_message_never_echoes_any_part_of_the_value(home):
    secret = _secret()
    r = reader(home, {"GNOMONKIT_CONTEXT_BUDGET": secret})
    res = r.check()
    assert any("GNOMONKIT_CONTEXT_BUDGET" in x for x in res["problems"])
    assert secret not in json.dumps(res) and secret[:6] not in json.dumps(res)


def test_show_and_migrate_and_explain_hide_a_credential_bearing_value(home):
    secret = _secret()
    write(home / "personal.toml", '[dispatch]\nalert_command = ["notify", "--token", "%s"]\n' % secret)
    r = reader(home)
    assert secret not in r.explain("dispatch.alert_command")
    assert secret not in json.dumps(r.get("dispatch.alert_command").as_dict(mask=True), default=str)
    assert secret not in json.dumps(r.migrate_report(), default=str)
    assert secret not in json.dumps([r.get(k).as_dict(mask=True) for k in ALL_KEYS], default=str)
