"""The start pass (interjector/startpass.py, dispatch.py's revive, limit-resume and stop-lifted wiring).

Every "should a session start now?" event runs the same pass: lookups give facts (unknown when they fail),
rules decide, and every candidate's decision is recorded with the rule that made it. Synthetic data only: made-up
projects under a temp root, a fake `claude` that records its calls, and rule files written by the tests.
"""
from __future__ import annotations

import copy
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import startpass as SP  # noqa: E402
from interjector import stopenforce as SE  # noqa: E402
from test_session_dispatch import env, recorded, spawned  # noqa: E402,F401  (env is a fixture)
from test_session_revive import PARENT, boot_env, dead  # noqa: E402

H = 3600.0
CLEAR = {"usage.stop_in_force": False, "usage.window_exhausted": False, "usage.project_at_ceiling": False,
         "project.paused": False, "session.finished": False}


def doc():
    return SP.defaults()


def decide(facts, d=None):
    return SP.decide(d or doc(), facts)


# ---- the format -------------------------------------------------------------------------------------
def test_the_shipped_defaults_validate_and_carry_the_three_locked_guards():
    d = doc()
    assert SP.validate(d) == []
    for fact in SP.GUARDS:
        assert any(SP.is_guard(r, fact) for r in d["rule"]), fact


BAD = """
format = 1
colour = "blue"

[pass]
max_resumes = -1
order = ["primary", "loudest"]
judge = "the-plan"
unmatched = "resume"
speed = 3

[[rule]]
id = "resume-before-guard"
why = "x"
when = { "session.role" = "primary" }
decide = "resume"

[[rule]]
id = "unknown-fact"
why = "x"
when = { "session.mood" = "happy" }
decide = "leave"

[[rule]]
id = "bad-decision"
why = "x"
when = { "project.paused" = true }
decide = "restart-everything"

[[rule]]
id = "wrong-type"
why = "x"
when = { "usage.stop_in_force" = "yes" }
decide = "leave"

[[rule]]
id = "bad-operator"
why = "x"
when = { "owner.open_orders" = { about = 2 } }
decide = "leave"

[[rule]]
id = "numeric-op-on-bool"
why = "x"
when = { "session.finished" = { gte = 1 } }
decide = "leave"

[[rule]]
id = "bad-enum"
why = "x"
when = { "session.was" = { in = ["mid-turn", "asleep"] } }
decide = "leave"

[[rule]]
id = "no-why"
when = { "session.finished" = true }
decide = "leave"

[[rule]]
id = "unknown-fact"
why = "x"
when = { "session.finished" = true }
decide = "leave"

[[rule]]
id = "shadowed"
why = "x"
when = { "session.role" = "primary", "session.was" = "mid-turn" }
decide = "leave"

[[rule]]
id = "extra-key"
why = "x"
when = { "session.finished" = true }
decide = "leave"
priority = 9

[[rule]]
id = "no-when"
why = "x"
decide = "leave"

[[rule]]
id = "guard-not-locked"
why = "x"
when = { "usage.stop_in_force" = true }
decide = "leave"
on_unknown = "match"
"""


def test_the_loader_flags_each_broken_rule(tmp_path):
    f = tmp_path / "bad.toml"
    f.write_text(BAD, encoding="utf-8")
    d, problem = SP.load_file(f)
    assert problem is None
    text = "\n".join(SP.validate(d))
    for needle in ("unknown top-level key 'colour'", "max_resumes must be", "unknown order key 'loudest'",
                   "judge must be one of", "unmatched must be one of", "[pass]: unknown key 'speed'",
                   "unknown fact 'session.mood'", "unknown decision 'restart-everything'",
                   "usage.stop_in_force cannot be 'yes'", "unknown operator 'about'", "gte needs a numeric fact",
                   "session.was cannot be 'asleep'", "(no-why): missing why", "(unknown-fact): duplicate id",
                   "(shadowed): unreachable, 'resume-before-guard'", "(extra-key): unknown key 'priority'",
                   "(no-when): missing when", "no locked stop guard", "no locked paused-project guard",
                   "no locked ceiling guard"):
        assert needle in text, needle


def test_a_file_that_does_not_parse_says_why(tmp_path):
    f = tmp_path / "x.toml"
    f.write_text("format = [", encoding="utf-8")
    d, problem = SP.load_file(f)
    assert d is None and "not valid TOML" in problem


@pytest.mark.parametrize("fact", ["project.paused", "usage.project_at_ceiling", "session.finished",
                                  "usage.window_exhausted"])
def test_a_stop_exception_must_know_every_guard_is_clear(fact):
    d = doc()
    del next(r for r in d["rule"] if r["id"] == "stop-orchestrator-with-work")["when"][fact]
    assert any("stop-orchestrator-with-work" in p and f"{fact} = false" in p for p in SP.validate(d))


def test_a_resume_rule_moved_above_the_guards_or_matching_on_unknown_is_refused():
    d = doc()
    r = next(r for r in d["rule"] if r["id"] == "restart-resumes")
    d["rule"].remove(r)
    d["rule"].insert(0, r)
    assert any("restart-resumes" in p and "usage.stop_in_force (true or false)" in p for p in SP.validate(d))
    d = doc()
    d["rule"][0]["on_unknown"] = "match"
    assert any('on_unknown = "skip"' in p for p in SP.validate(d))
    d = doc()
    d["rule"] = [r for r in d["rule"] if r["id"] != "paused-project"]
    assert any("no locked paused-project guard" in p for p in SP.validate(d))


# ---- the condition language ----------------------------------------------------------------------------
def test_operators_unknown_facts_and_wrong_types():
    num = {"id": "n", "when": {"owner.open_orders": {"gte": 2}}, "decide": "resume"}
    assert SP.matches(num, {"owner.open_orders": 2}) and not SP.matches(num, {"owner.open_orders": 1})
    assert not SP.matches(num, {"owner.open_orders": "2"}) and not SP.matches(num, {"owner.open_orders": True})
    neg = {"id": "g", "when": {"session.role": {"not": "sub"}}, "decide": "leave"}
    assert SP.matches(neg, {"session.role": "primary"}) and not SP.matches(neg, {"session.role": "sub"})
    assert not SP.matches(neg, {})
    guard = {"id": "x", "when": {"session.finished": True}, "decide": "leave", "on_unknown": "match"}
    assert SP.matches(guard, {}) and SP.matches(guard, {"session.finished": None})
    assert SP.matches(guard, {"session.finished": "true"})          # a string for a bool is unknown: it holds
    assert not SP.matches(guard, {"session.finished": False})
    plain = {"id": "f", "when": {"usage.window_exhausted": False}, "decide": "resume"}
    assert not SP.matches(plain, {"usage.window_exhausted": 0})      # 0 is not false
    assert decide({"usage.stop_in_force": "true", "session.role": "primary", "event": "restart",
                   "project.paused": False, "usage.project_at_ceiling": False}) == ("leave", "stop-leaves-everything")


# ---- the defaults decide as today, behind the guards ---------------------------------------------------
@pytest.mark.parametrize("event,rule", [("restart", "restart-resumes"), ("limit-reset", "limit-reset-resumes")])
def test_with_everything_clear_today_s_behaviour_resumes(event, rule):
    assert decide({**CLEAR, "event": event, "session.role": "sub", "session.was": "mid-turn"}) == ("resume", rule)


def test_a_restart_during_a_stop_resumes_nothing_but_the_orchestrator_with_work():
    stop = {**CLEAR, "event": "restart", "usage.stop_in_force": True, "orchestrator.has_work": False}
    for role in ("orchestrator", "primary", "sub"):
        for was in ("mid-turn", "waiting-on-user", "idle"):
            assert decide({**stop, "session.role": role, "session.was": was}) == ("leave", "stop-leaves-everything")
    orch = {**stop, "session.role": "orchestrator", "session.was": "idle", "orchestrator.has_work": True}
    assert decide(orch) == ("resume", "stop-orchestrator-with-work")
    for flip, v in (("usage.window_exhausted", True), ("usage.window_exhausted", None), ("project.paused", True),
                    ("project.paused", None), ("usage.project_at_ceiling", None), ("session.finished", True)):
        assert decide({**orch, flip: v})[0] == "leave", (flip, v)


def test_paused_and_ceiling_guards_hold_on_a_known_true_and_on_unknown():
    base = {**CLEAR, "event": "restart", "session.role": "primary", "session.was": "mid-turn"}
    assert decide({**base, "project.paused": True}) == ("leave", "paused-project")
    assert decide({**base, "project.paused": None}) == ("leave", "paused-project")
    assert decide({**base, "usage.project_at_ceiling": True}) == ("leave", "project-at-ceiling")
    assert decide({**base, "usage.project_at_ceiling": None}) == ("leave", "project-at-ceiling")


# ---- lookups: a failure is unknown, and every guard reading it holds ----------------------------------
NOW = 1_790_000_000.0
METER = {"pct": 50.0, "resets": NOW + 86400}
CEIL = {"all": None, "warn_points": 5.0, "projects": [{"folder": "/work/demo-app", "at": 90.0}], "problems": []}
WINDOWS = {"five_hour": {"pct": 40.0, "resets": NOW + 3600}, "seven_day": {"pct": 50.0, "resets": NOW + 86400}}


def ufacts(**kw):
    args = dict(project="/work/demo-app", order=None, meter7=METER, ceilings=CEIL, windows=WINDOWS, now=NOW)
    args.update(kw)
    return SP.usage_facts(**args)


def test_usage_lookup_reads_the_stop_the_ceiling_and_the_window():
    f = ufacts()
    assert f == {"usage.stop_in_force": False, "usage.project_at_ceiling": False, "usage.window_exhausted": False,
                 "usage.max_window_pct": 50.0}
    assert ufacts(order={"id": "order:1"})["usage.stop_in_force"] is True
    hot = ufacts(meter7=dict(METER, pct=95.0))
    assert hot["usage.project_at_ceiling"] is True and hot["usage.stop_in_force"] is True
    spent = ufacts(windows=dict(WINDOWS, five_hour={"pct": 100.0, "resets": NOW + 60}))
    assert spent["usage.window_exhausted"] is True
    assert ufacts(reset_at=NOW + 600)["usage.window_exhausted"] is True          # the limit's window not reset yet
    assert ufacts(reset_at=NOW - 600)["usage.window_exhausted"] is False
    assert ufacts(project="/elsewhere")["usage.project_at_ceiling"] is False      # no ceiling there


@pytest.mark.parametrize("broken,unknown", [
    ({"order": ...}, ["usage.stop_in_force"]),
    ({"meter7": None}, ["usage.stop_in_force", "usage.project_at_ceiling"]),
    ({"ceilings": ...}, ["usage.stop_in_force", "usage.project_at_ceiling"]),
    ({"windows": ...}, ["usage.window_exhausted", "usage.max_window_pct"]),
])
def test_each_failed_usage_lookup_is_unknown_and_its_guards_hold(broken, unknown):
    f = ufacts(**broken)
    for fact in unknown:
        assert f[fact] is None, fact
    facts = {**CLEAR, **f, "event": "restart", "session.role": "primary", "session.was": "mid-turn"}
    d, rid = decide(facts)
    if "usage.stop_in_force" in unknown:
        assert (d, rid) == ("leave", "stop-leaves-everything")
    elif "usage.window_exhausted" in unknown:
        # The orchestrator's stop exception needs a known unspent window; with it unknown it stays down.
        orch = {**facts, "usage.stop_in_force": True, "session.role": "orchestrator", "orchestrator.has_work": True}
        assert decide(orch) == ("leave", "stop-leaves-everything")


def test_the_sessions_projects_queue_and_owner_lookups_answer_unknown_when_they_fail():
    assert SP.queue_waiting(..., "s1") is None
    assert SP.queue_waiting([{"session": "s1", "state": "waiting"}, {"session": "s2"}], "s1") == 1
    assert SP.exempt_ids(...) is None
    assert SP.exempt_ids({"exempt": {"s1": {"until": SE.iso(time.time() + 600)}}}) == {"s1"}

    def broken(sid):
        raise ValueError("broken queue")
    assert SP.open_answers("s1", read=broken) is None
    assert SP.open_answers("s1", read=lambda sid: {"records": [{"state": "queued"}, {"state": "acted"}]}) == 1


# ---- the pass: order, cap, the judge ------------------------------------------------------------------
def cand(i, **facts):
    return {"id": f"s{i}", "name": f"demo:{i}", "facts": {**CLEAR, "session.was": "mid-turn", **facts}}


def test_resumes_go_in_the_pass_order_and_the_cap_leaves_the_rest_for_the_next_pass():
    d = doc()
    d["pass"]["max_resumes"] = 2
    rows = SP.evaluate(d, "restart", [cand(1, **{"session.role": "sub"}), cand(2, **{"session.role": "primary"}),
                                      cand(3, **{"session.role": "orchestrator"}),
                                      cand(4, **{"session.role": "primary", "project.paused": True})])
    assert [(r["id"], r["decision"], r["rule"]) for r in rows] == [
        ("s3", "resume", "restart-resumes"), ("s2", "resume", "restart-resumes"),
        ("s1", "leave", SP.CAP_RULE), ("s4", "leave", "paused-project")]
    assert rows[2]["capped_by"] == "restart-resumes"


def unmatched_doc():
    d = doc()
    d["rule"] = [r for r in d["rule"] if r["id"] not in ("restart-resumes",)]
    d["pass"]["unmatched"] = "ask-judge"
    return d


def test_an_unmatched_case_is_left_and_listed_with_the_judge_off():
    [row] = SP.evaluate(unmatched_doc(), "restart", [cand(1, **{"session.role": "sub"})], judge=None)
    assert row["decision"] == "leave" and row["rule"] == SP.UNMATCHED_RULE and row["judged"] is False
    assert any("leave: demo:1" in ln for ln in SP.pass_lines(SP.record("restart", {"source": "defaults"}, {},
                                                                         [row], dry_run=True)))


def test_a_fake_judge_decides_and_an_unparseable_or_failing_one_leaves():
    seen = []

    def ask(prompt, model):
        seen.append(prompt)
        return 'sure: {"decision": "hand-to-primary", "reason": "its primary carries the work"}'
    judge = SP.make_judge("local", "tiny-model", ask=ask)
    [row] = SP.evaluate(unmatched_doc(), "restart", [cand(1, **{"session.role": "sub"})], judge=judge)
    assert row["decision"] == "hand-to-primary" and row["judged"] is True and "primary carries" in row["why"]
    assert '"session.role": "sub"' in seen[0] and "nearly matched" in seen[0]
    for answer in ("no json here", '{"decision": "resume-everything"}'):
        j = SP.make_judge("api", ask=lambda p, m, a=answer: a)
        [row] = SP.evaluate(unmatched_doc(), "restart", [cand(1, **{"session.role": "sub"})], judge=j)
        assert row["decision"] == "leave" and row["judge_failed"] is True

    def boom(p, m):
        raise TimeoutError("late")
    [row] = SP.evaluate(unmatched_doc(), "restart", [cand(1, **{"session.role": "sub"})],
                        judge=SP.make_judge("local", "m", ask=boom))
    assert row["decision"] == "leave"
    assert SP.make_judge("off") is None


def test_the_judge_never_runs_on_what_a_guard_left():
    asked = []
    judge = SP.make_judge("local", "m", ask=lambda p, m: asked.append(p) or '{"decision": "resume", "reason": "x"}')
    [row] = SP.evaluate(unmatched_doc(), "restart", [cand(1, **{"session.role": "sub", "usage.stop_in_force": True})],
                        judge=judge)
    assert row["decision"] == "leave" and row["rule"] == "stop-leaves-everything" and asked == []


def test_the_judge_route_is_the_setting_unless_the_file_turns_it_off():
    d = doc()
    assert SP.judge_route(d, "local") == "local" and SP.judge_route(d, "bogus") == "off"
    d["pass"]["judge"] = "off"
    assert SP.judge_route(d, "api") == "off"


# ---- reachability ----------------------------------------------------------------------------------------
def test_reachability_names_the_one_step_that_restores_the_orchestrator():
    assert SP.reachability([], configured=False) == (None, None)
    assert SP.reachability([{"id": "o1", "sessionId": "x", "process": True, "remote": True}], True) == (True, None)
    ok, step = SP.reachability([{"id": "o1", "sessionId": "x", "process": True, "remote": False}], True)
    assert ok is False and "Remote Control is off" in step["title"] and "attach o1" in step["command"]
    ok, step = SP.reachability([{"id": "o1", "sessionId": "x", "process": False, "remote": True}], True)
    assert ok is False and "revive --only o1" in step["command"]
    ok, step = SP.reachability([], True)
    assert ok is False and step["key"] == "no-primary"
    state = {}
    assert SP.once(state, "reach", "k") and not SP.once(state, "reach", "k")


# ---- rule changes: logged, layered, undoable; locked rules and the user's file untouched ---------------
@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "gk"
    h.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    return h


def test_changes_layer_over_the_rules_and_undo_puts_them_back(home):
    new = {"when": {"event": "timer", "session.role": "sub"}, "decide": "leave"}
    rec = SP.change("set", "timer-leaves-subs", "a timer never wakes a sub", "orchestrator", rule=new,
                    before_rule="restart-resumes")
    eff = SP.effective()
    ids = [r["id"] for r in eff["doc"]["rule"]]
    assert ids.index("timer-leaves-subs") == ids.index("restart-resumes") - 1 and eff["applied"] == [rec["id"]]
    dis = SP.change("disable", "restart-resumes", "hold restarts for now", "orchestrator")
    assert "restart-resumes" not in [r["id"] for r in SP.effective()["doc"]["rule"]]
    assert SP.decide(SP.effective()["doc"], {**CLEAR, "event": "restart"}) == ("leave", SP.UNMATCHED_RULE)
    view = SP.changes_view()
    assert view["unseen"] == 2 and view["log"][0]["id"] == dis["id"] and view["log"][0]["undoable"]
    SP.change("undo", "", "back", "owner", of=dis["id"])
    assert "restart-resumes" in [r["id"] for r in SP.effective()["doc"]["rule"]]
    with pytest.raises(SP.RulesError, match="undone already"):
        SP.change("undo", "", "again", "owner", of=dis["id"])
    SP.change("seen", [rec["id"]], "", "owner")
    assert SP.changes_view()["unseen"] == 0
    lines = (home / "dispatch" / "start-rules.changes.jsonl").read_text(encoding="utf-8").splitlines()
    assert all({"id", "time", "op", "who"} <= set(json.loads(ln)) for ln in lines)


def test_a_locked_rule_and_a_change_that_breaks_the_rules_are_refused(home):
    with pytest.raises(SP.RulesError, match="locked"):
        SP.change("disable", "stop-leaves-everything", "why not", "orchestrator")
    with pytest.raises(SP.RulesError, match="locked"):
        SP.change("set", "paused-project", "x", "orchestrator", rule={"when": {"project.paused": True},
                                                                     "decide": "resume"})
    with pytest.raises(SP.RulesError, match="cannot lock"):
        SP.change("set", "mine", "x", "orchestrator", rule={"when": {"event": "timer"}, "decide": "leave",
                                                           "locked": True})
    with pytest.raises(SP.RulesError, match="above the guards"):       # a resume above the guards
        SP.change("set", "early", "x", "orchestrator", rule={"when": {"event": "restart"}, "decide": "resume"},
                  before_rule="stop-leaves-everything")
    # Even a rule the checker would accept above the stop guard is the owner's file's to make, not the log's.
    exception = {"when": {"usage.stop_in_force": True, "session.role": "sub", **{k: v for k, v in CLEAR.items()
                                                                               if k != "usage.stop_in_force"}},
                 "decide": "resume"}
    with pytest.raises(SP.RulesError, match="above the guards"):
        SP.change("set", "subs-in-a-stop", "x", "orchestrator", rule=exception,
                  before_rule="stop-leaves-everything")
    with pytest.raises(SP.RulesError, match="why"):
        SP.change("disable", "finished", "", "orchestrator")
    assert SP.read_changes() == []


def test_a_user_file_replaces_the_defaults_and_a_bad_one_falls_back(home, tmp_path):
    mine = doc()
    mine["pass"]["max_resumes"] = 1
    mine["rule"] = [r for r in mine["rule"] if r["id"] != "limit-reset-resumes"]
    f = tmp_path / "rules.toml"
    f.write_text(SP.to_toml(mine), encoding="utf-8")
    eff = SP.effective(str(f))
    assert eff["source"] == "file" and eff["doc"]["pass"]["max_resumes"] == 1 and eff["problems"] == []
    bad = copy.deepcopy(mine)
    bad["rule"] = [r for r in bad["rule"] if r["id"] != "stop-leaves-everything"]
    f.write_text(SP.to_toml(bad), encoding="utf-8")
    eff = SP.effective(str(f))
    assert eff["source"] == "defaults" and "no locked stop guard" in eff["problems"][0]
    # A change the file later locks is skipped, whoever made it.
    f.write_text(SP.to_toml(mine), encoding="utf-8")
    SP.change("disable", "finished", "x", "orchestrator", user_file=str(f))
    next(r for r in mine["rule"] if r["id"] == "finished").update(locked=True)
    f.write_text(SP.to_toml(mine), encoding="utf-8")
    eff = SP.effective(str(f))
    assert "finished" in [r["id"] for r in eff["doc"]["rule"]] and eff["skipped"]


# ---- the wiring: revive, limit-resume and a lifted stop run the pass -----------------------------------
def agents(env, entries):
    env["agents"](list(entries) + [PARENT])


def record(env, *entries, **fields):
    recorded(env, *entries, **dict({"parent_id": PARENT["sessionId"]}, **fields))


def resumes(env):
    return [c["args"][c["args"].index("--resume") + 1] for c in spawned(env) if "--resume" in c["args"]]


def order_stop(env):
    d = env["home"] / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "stop-order.json").write_text(json.dumps({"id": "order:1", "why": "synthetic stop", "by": "owner",
                                                   "at": SE.iso(time.time())}), encoding="utf-8")


def last_pass(env):
    return json.loads((env["home"] / "dispatch" / "start-pass.json").read_text(encoding="utf-8"))


def test_a_restart_during_a_usage_stop_resumes_nothing_and_records_the_rule(env):
    sub, prim = dead(env, 1), dead(env, 2, "working", "beta-site")
    agents(env, [sub, prim])
    record(env, sub)
    record(env, prim, role="primary")
    order_stop(env)
    rc, out, err = env["run"]("revive", "--dry-run", env_extra=boot_env())
    assert rc == 0, err
    assert "stop-leaves-everything" in out and "would resume" not in out
    rc, out, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert resumes(env) == []                                     # no session, no model turn
    rec = last_pass(env)
    assert rec["event"] == "restart" and not rec["dry_run"]
    assert sorted((r["decision"], r["rule"]) for r in rec["rows"]) == [("leave", "stop-leaves-everything")] * 2
    audit = (env["home"] / "dispatch" / "audit.jsonl").read_text(encoding="utf-8")
    assert '"event": "start-pass"' in audit
    held = json.loads((env["home"] / "dispatch" / "start-pass-state.json").read_text(encoding="utf-8"))["held"]
    assert set(held) == {"2222-1", "2222-2"}
    rc, out, _ = env["run"]("list", env_extra=boot_env())
    assert "start pass (restart" in out


def test_a_user_rule_file_still_cannot_resume_during_a_stop(env, tmp_path):
    s = dead(env, 1, "working")
    agents(env, [s])
    record(env, s)
    order_stop(env)
    mine = SP.defaults()
    mine["rule"].insert(5, {"id": "always", "why": "resume every sub", "when": {"event": "restart", "session.role": "sub"},
                            "decide": "resume"})
    f = tmp_path / "rules.toml"
    f.write_text(SP.to_toml(mine), encoding="utf-8")
    rc, out, err = env["run"]("revive", env_extra=boot_env(GNOMONKIT_DISPATCH_START_RULES=str(f)))
    assert rc == 0, err
    assert resumes(env) == [] and last_pass(env)["rules"] == "file"


def test_a_restart_with_work_in_flight_and_a_paused_project(env):
    a, b = dead(env, 1, "working", "alpha-shop"), dead(env, 2, "working", "beta-site")
    agents(env, [a, b])
    record(env, a)
    record(env, b)
    rc, out, err = env["run"]("revive", env_extra=boot_env(GNOMONKIT_DISPATCH_PAUSED_PROJECTS="alpha-shop"))
    assert rc == 0, err
    assert resumes(env) == ["2222-2"]
    rows = {r["id"]: r for r in last_pass(env)["rows"]}
    assert (rows["rv01"]["decision"], rows["rv01"]["rule"]) == ("leave", "paused-project")
    assert (rows["rv02"]["decision"], rows["rv02"]["rule"]) == ("resume", "restart-resumes")


def stuck(env, i, folder="alpha-shop"):
    return {"cwd": str(env["projects"] / folder), "kind": "background", "id": "lr%02d" % i, "pid": 800 + i,
            "status": "idle", "sessionId": "4444-%d" % i, "name": "%s:job%d" % (folder, i), "state": "blocked",
            "startedAt": int((time.time() - 8 * H) * 1000)}


def test_a_limit_reset_runs_the_pass_and_a_stop_holds_it(env):
    from test_limit_resume import setup, stops
    s = stuck(env, 1)
    setup(env, s, **{"lr01": {"role": "primary"}})
    order_stop(env)
    rc, out, err = env["run"]("limit-resume", "--all")
    assert rc == 0, err
    assert stops(env) == [] and "stop-leaves-everything" in out
    assert last_pass(env)["event"] == "limit-reset"
    (env["home"] / "dispatch" / "stop-order.json").unlink()
    rc, out, err = env["run"]("limit-resume", "--dry-run")
    assert rc == 0 and "would resume" in out and "[rule limit-reset-resumes]" in out, err


def test_a_lifted_stop_tells_a_running_session_and_resumes_one_the_restart_left(env):
    told = {"cwd": str(env["projects"] / "alpha-shop"), "kind": "background", "id": "sl01", "pid": 901,
            "status": "idle", "sessionId": "5555-1", "name": "alpha-shop:job1", "state": "idle",
            "startedAt": int((time.time() - H) * 1000)}
    left = dead(env, 2, "working", "beta-site")
    agents(env, [told, left])
    record(env, told)
    record(env, left)
    d = env["home"] / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "stop-enforce.json").write_text(json.dumps({"active": ["order:1"], "sessions": {
        "5555-1": {"stop": "order:1", "name": "alpha-shop:job1", "state": SE.COMPLIED}}}), encoding="utf-8")
    (d / "start-pass-state.json").write_text(json.dumps({"held": {"2222-2": {
        "key": "rv02", "id": "rv02", "sessionId": "2222-2", "name": "beta-site:job2", "role": "sub",
        "folder": left["cwd"], "project": left["cwd"], "was": "working"}}}), encoding="utf-8")
    rc, out, err = env["run"]("start-pass", "--event", "stop-lifted", "--dry-run")
    assert rc == 0, err
    assert "stop-lifted-resumes" in out and resumes(env) == []
    rc, out, err = env["run"]("start-pass", "--event", "stop-lifted")
    assert rc == 0, err
    assert resumes(env) == ["2222-2"]
    assert "2222-2" not in json.loads((d / "start-pass-state.json").read_text(encoding="utf-8")).get("held", {})


def test_rules_show_check_and_an_agent_cannot_change_the_rules(env, tmp_path):
    rc, out, err = env["run"]("rules", "show")
    assert rc == 0 and "stop-leaves-everything" in out and "# rules in effect: defaults" in out, err
    rc, out, _ = env["run"]("rules", "check", "--facts", json.dumps({"usage.stop_in_force": True}))
    assert rc == 0 and "leave (rule stop-leaves-everything)" in out
    f = tmp_path / "bad.toml"
    f.write_text(BAD, encoding="utf-8")
    rc, out, _ = env["run"]("rules", "check", str(f))
    assert rc == 1 and "no locked stop guard" in out


def test_the_board_lists_the_last_pass_and_offers_undo(home):
    from interjector import board as B
    rec = SP.change("disable", "finished", "test", "orchestrator")
    html = B._start_rules_block(SP.view())
    assert "Start rules" in html and "rules-undo" in html and rec["id"] in html and "Undo all unseen" in html
    from interjector import boardserver as BS
    assert BS.build("rules-undo", {"id": rec["id"]}) == ("dispatch", ["rules", "undo", rec["id"], "--why",
                                                                       "undone from the board", "--from-board"])
    assert BS.build("rules-seen", {"id": "all"})[1][:3] == ["rules", "seen", "all"]
    with pytest.raises(BS.BadRequest):
        BS.build("rules-undo", {"id": "all"})


# ---- review findings: fail closed on broken inputs ------------------------------------------------------
def test_a_rule_id_of_the_wrong_type_is_a_problem_not_a_crash(home, tmp_path):
    f = tmp_path / "rules.toml"
    f.write_text(SP.to_toml(SP.defaults()).replace('id = "finished"', "id = [1]"), encoding="utf-8")
    eff = SP.effective(str(f))
    assert eff["source"] == "defaults" and "missing id" in eff["problems"][0]


def test_a_broken_stop_order_file_holds_every_session_on_a_restart(env):
    s = dead(env, 1, "working")
    agents(env, [s])
    record(env, s)
    d = env["home"] / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "stop-order.json").write_text("{half written", encoding="utf-8")
    rc, out, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert resumes(env) == []
    rec = last_pass(env)
    assert rec["rows"][0]["rule"] == "stop-leaves-everything" and rec["lookups"]["usage"].startswith("unknown")


def test_a_broken_allocation_file_holds_every_session_on_a_restart(env):
    s = dead(env, 1, "working")
    agents(env, [s])
    record(env, s)
    (env["home"] / "usage-allocation.toml").write_text("[ceilings\nall = ", encoding="utf-8")
    rc, out, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert resumes(env) == [] and last_pass(env)["rows"][0]["decision"] == "leave"



def _dispatch():
    import importlib.util
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_start_pass", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_start_pass"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("kind,allowed", [("sub", False), ("primary", False), ("orchestrator", True)])
def test_only_the_owner_or_the_orchestrator_changes_or_marks_the_rules(home, monkeypatch, capsys, kind, allowed):
    d = _dispatch()
    monkeypatch.setattr(d.B, "fetch_agents", lambda *a, **k: ([], None))
    monkeypatch.setattr(d, "restricted_caller", lambda: True)
    monkeypatch.setattr(d, "caller_kind", lambda entries=None: kind)
    monkeypatch.setattr(d, "caller_label", lambda entries=None: f"demo:{kind}")
    for argv in (["rules", "disable", "finished", "--why", "x"], ["rules", "seen", "all"]):
        rc = d.cmd_rules(d.parser().parse_args(argv))
        assert (rc == 0) is allowed, (argv, capsys.readouterr())
        if not allowed:
            assert "for the owner and the orchestrator" in capsys.readouterr().err
    changes = SP.read_changes()
    assert bool(changes) is allowed
    if allowed:
        assert changes[0]["who"] == "demo:orchestrator" and SP.changes_view()["unseen"] == 0
