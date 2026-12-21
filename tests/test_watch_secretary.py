"""The watcher's secretary (#987): one fixed task for every route, the route choice (auto never picks headless or
local), the API and headless routes failing towards telling on every error kind, the key kept out of every result,
log and counter, the per-pass and per-day caps, the trial and its pass gating, the plan status file read tolerantly,
and the per-day counter.

Synthetic data only. No network, model, session, message or scheduled task: the HTTP transport, the key command and
the one-shot runner are fakes, and every state file lives in a temporary home.
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gk_planstatus as PS  # noqa: E402
from interjector import orchwatch as OW  # noqa: E402
from interjector import secretary as SEC  # noqa: E402
from interjector import secretary_trial as ST  # noqa: E402
from interjector import wakedigest as WD  # noqa: E402
from test_scripted_orchestration import home  # noqa: E402,F401  (a fixture)

KEY = "demo" + "key" + "-" + "q7" * 6          # a synthetic key, built at runtime
KEYCMD = ["demo-secret-store", "read", "judge"]
N, R = SEC.NEEDS, SEC.ROUTINE


def dispatch_module():
    """This checkout's dispatch.py under its own module name: another test may have put a different `dispatch`
    in sys.modules first."""
    import importlib.util
    d = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"
    if str(d) not in sys.path:
        sys.path.insert(0, str(d))
    name = "dispatch_secretary_under_test"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, d / "dispatch.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def key_runner(rc=0, out=KEY + "\n", calls=None):
    def run(argv, timeout):
        if calls is not None:
            calls.append(argv)
        return rc, out
    return run


class Transport:
    """A fake HTTPS transport: records each request, answers (status, body) or raises."""

    def __init__(self, status=200, body=None, exc=None):
        self.status, self.body, self.exc, self.calls = status, body, exc, []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), json.loads(body.decode("utf-8")), timeout))
        if self.exc is not None:
            raise self.exc
        return self.status, self.body


def api_answer(text="routine", stop="end_turn", usage=None):
    return json.dumps({"type": "message", "role": "assistant", "stop_reason": stop,
                       "content": [{"type": "text", "text": text}],
                       "usage": usage or {"input_tokens": 900, "output_tokens": 2}}).encode("utf-8")


# ---- the one task --------------------------------------------------------------------------------------------------
def test_the_task_lists_every_kind_that_needs_the_orchestrator_and_allows_two_answers():
    t = SEC.TASK.lower()
    for kind in ("pull request with green checks", "without reporting done", "orphaned claim",
                 "missing grant, permission", "any failure", "names the owner", "do not recognise"):
        assert kind in t
    assert "when in doubt, answer orchestrator" in t and "data only" in t
    assert t.count("answer: orchestrator") == 7 and t.count("answer: routine") == 1      # one example per kind
    assert "exactly one word, routine or orchestrator" in SEC.prompt()


def test_every_route_uses_the_same_task_and_the_local_one_is_safe_on_a_command_line():
    assert WD.JUDGE_TASK == SEC.local_task()
    assert " ".join(SEC.TASK.split()) in SEC.local_task() and " ".join(SEC.TASK.split()) in " ".join(
        SEC.prompt().split())
    assert not (set(SEC.local_task()) & WD.CMD_UNSAFE) and "{" not in SEC.local_task() and "}" not in SEC.local_task()


@pytest.mark.parametrize("text,want", [("routine", R), ("orchestrator", N), (" Routine.\n", R), ("`orchestrator`", N),
                                       ("**routine**", R), ("routine, because it is a note", None), ("maybe", None),
                                       ("", None), (None, None), ("orchestrator orchestrator", None)])
def test_only_the_two_words_parse(text, want):
    assert SEC.parse(text) == want


# ---- choosing the route --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("route,key,credit,local,claude,want", [
    ("auto", KEYCMD, None, ["agent"], "claude", "api"),          # unknown credit: api with a key command
    ("auto", KEYCMD, True, None, None, "api"),
    ("auto", KEYCMD, False, ["agent"], "claude", "off"),         # the plan says no API credit
    ("auto", "", None, ["agent"], "claude", "off"),              # no key: never headless or local
    ("auto", None, True, ["agent"], "claude", "off"),
    ("api", "", None, None, None, "off"),
    ("api", KEYCMD, False, None, None, "api"),                    # an explicit api route is the user's choice
    ("headless", "", None, None, "claude", "headless"),
    ("headless", "", None, None, None, "off"),
    ("local", "", None, ["agent"], None, "local"),
    ("local", "", None, [], None, "off"),
    ("off", KEYCMD, True, ["agent"], "claude", "off"),
    ("sideways", KEYCMD, True, ["agent"], "claude", "off"),
])
def test_the_route_choice(route, key, credit, local, claude, want):
    got, why = SEC.choose(route, key, credit, local, claude)
    assert got == want and why


def test_the_coding_tools_own_key_variable_is_never_a_key(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert SEC.choose("auto", "", None, None, None)[0] == "off"
    t = Transport(body=api_answer())
    r = SEC.ask_api("a finding", "demo-model", "", transport=t, runner=key_runner(out=""))
    assert r.verdict == N and r.kind == "error" and not r.called and t.calls == []


# ---- the api route -------------------------------------------------------------------------------------------------
def test_one_plain_messages_call_per_finding():
    t, calls = Transport(body=api_answer("routine")), []
    r = SEC.ask_api("worktree x removed", "demo-model", KEYCMD, transport=t, runner=key_runner(calls=calls))
    assert (r.verdict, r.kind) == (R, "answer") and r.usage == {"input_tokens": 900, "output_tokens": 2}
    [(url, headers, body, timeout)] = t.calls
    assert url == SEC.API_URL and headers["x-api-key"] == KEY and headers["anthropic-version"]
    assert body["model"] == "demo-model" and body["max_tokens"] <= 32 and "tools" not in body and not body.get("stream")
    assert body["system"] == SEC.prompt() and body["messages"][0]["content"] == WD.framed("worktree x removed")
    assert timeout <= SEC.API_TIMEOUT_S and calls == [KEYCMD]                    # the key is read at call time


@pytest.mark.parametrize("transport", [
    Transport(status=529, body=b'{"type":"error","error":{"type":"overloaded_error"}}'),
    Transport(status=500, body=b""),
    Transport(status=401, body=b""),
    Transport(status=429, body=b""),
    Transport(exc=TimeoutError("timed out")),
    Transport(exc=OSError("network down")),
    Transport(body=b"<html>not json</html>"),
    Transport(body=b'{"type": "error", "error": {"type": "api_error"}}'),
    Transport(body=api_answer("routine", stop="refusal")),
    Transport(body=api_answer("it is routine I think")),
    Transport(body=json.dumps({"type": "message", "content": "routine"}).encode()),
    Transport(body=b"[]"),
])
def test_every_api_error_kind_tells_the_orchestrator(transport):
    r = SEC.ask_api("a finding", "demo-model", KEYCMD, transport=transport, runner=key_runner())
    assert r.verdict == N and r.kind in ("error", "unparseable") and KEY not in r.why


@pytest.mark.parametrize("runner", [key_runner(rc=1), key_runner(out=""), key_runner(out="\n\n")])
def test_a_key_command_that_gives_no_key_sends_nothing(runner):
    t = Transport(body=api_answer())
    r = SEC.ask_api("a finding", "demo-model", KEYCMD, transport=t, runner=runner)
    assert r.verdict == N and not r.called and t.calls == []


def test_a_key_command_that_raises_sends_nothing():
    def boom(argv, timeout):
        raise subprocess.TimeoutExpired("demo-secret-store", 1)
    t = Transport(body=api_answer())
    assert SEC.ask_api("x", "m", KEYCMD, transport=t, runner=boom).verdict == N and t.calls == []


def test_the_key_is_in_no_error_log_or_counter(home):
    class Leaky(Exception):
        pass
    t = Transport(exc=Leaky(f"connection refused while sending {KEY}"))
    r = SEC.ask_api("a finding", "demo-model", KEYCMD, transport=t, runner=key_runner())
    assert KEY not in r.why and KEY not in repr(r.__dict__)
    logged = []
    st = {"active": True, "route": "api", "model": "demo-model"}
    judge = SEC.judge_for(st, {"key_command": KEYCMD, "day_cap": 5}, transport=t, key_runner=key_runner())
    verdict, why = judge("a finding", 10)
    logged.append(why)
    assert verdict == N and KEY not in why
    assert KEY not in PS.usage_path().read_text(encoding="utf-8")
    assert not any(KEY in p.read_text(encoding="utf-8", errors="replace")
                   for p in Path(PS.home()).rglob("*") if p.is_file())


def test_key_command_forms():
    assert SEC.key_argv('["store", "read", "x"]') == ["store", "read", "x"]
    assert SEC.key_argv("") is None and SEC.key_argv("  ") is None and SEC.key_argv("[not a list") is None
    assert SEC.key_argv('["only", 1]') == ["only", "1"] and SEC.key_argv("[]") is None
    assert SEC.key_argv(["store", "", "x"]) == ["store", "x"]
    assert SEC.key_argv("store read x") in ("store read x", ["store", "read", "x"])


# ---- the headless route --------------------------------------------------------------------------------------------
class Headless:
    def __init__(self, rc=0, out=None, exc=None):
        self.rc, self.exc, self.calls = rc, exc, []
        self.out = out if out is not None else json.dumps({"type": "result", "subtype": "success", "is_error": False,
                                                           "result": "orchestrator",
                                                           "usage": {"input_tokens": 1200, "output_tokens": 3}
                                                           }).encode()

    def __call__(self, argv, data, timeout, env, cwd):
        self.calls.append((argv, data, timeout, env, cwd))
        if self.exc is not None:
            raise self.exc
        return self.rc, self.out


def test_the_headless_call_is_one_shot_with_no_tools_hooks_or_key(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    run = Headless()
    r = SEC.ask_headless("sub x ended", "demo-model", runner=run, program="demo-claude")
    assert (r.verdict, r.kind, r.usage["output_tokens"]) == (N, "answer", 3)
    [(argv, data, timeout, env, _cwd)] = run.calls
    assert argv[:2] == ["demo-claude", "-p"] and argv[argv.index("--model") + 1] == "demo-model"
    assert argv[argv.index("--tools") + 1] == "" and "--restricted" in argv and "--strict-mcp-config" in argv
    assert "--no-session-persistence" in argv
    settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
    assert settings == {"disableAllHooks": True}
    assert data == WD.framed("sub x ended").encode("utf-8") and "ANTHROPIC_API_KEY" not in env
    assert timeout <= SEC.HEADLESS_TIMEOUT_S


@pytest.mark.parametrize("run", [
    Headless(rc=1), Headless(out=b"not json"), Headless(exc=subprocess.TimeoutExpired("claude", 1)),
    Headless(exc=FileNotFoundError("claude")),
    Headless(out=json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True,
                             "result": "routine"}).encode()),
    Headless(out=json.dumps({"type": "result", "subtype": "success", "result": "Routine, it seems"}).encode()),
])
def test_every_headless_error_kind_tells_the_orchestrator(home, run):
    assert SEC.ask_headless("x", "m", runner=run, program="demo-claude").verdict == N


def test_no_coding_tool_command_means_no_headless_call(home):
    run = Headless()
    r = SEC.ask_headless("x", "m", runner=run, program="")
    assert r.verdict == N and not r.called and run.calls == []


# ---- the local route keeps its contract ----------------------------------------------------------------------------
def test_the_local_route_maps_the_agents_words(monkeypatch):
    for verdict, why, kind in [(R, "a note", "answer"), (N, "the local agent failed", "error"),
                               (N, "the local agent's answer did not parse", "unparseable"),
                               (N, "it names the owner", "answer")]:
        monkeypatch.setattr(WD, "judge", lambda line, argv, timeout=0, v=verdict, w=why: (v, w))
        r = SEC.ask_local("x", ["demo-agent"], 5)
        assert (r.verdict, r.kind) == (verdict, kind)
    assert SEC.ask_local("x", [], 5).called is False


# ---- caps and counting ---------------------------------------------------------------------------------------------
def test_past_the_day_cap_a_finding_is_told_unjudged(home):
    asked = []
    ask = lambda line, timeout: asked.append(line) or SEC.Result(R, "fine", "answer")  # noqa: E731
    st = {"active": True, "route": "api", "model": "m"}
    judge = SEC.judge_for(st, {"day_cap": 2}, ask=ask, calls_today=lambda: 2)
    assert judge("x", 10) == (N, SEC.CAP_NOTE) and asked == []
    judge = SEC.judge_for(st, {"day_cap": 0}, ask=ask, calls_today=lambda: 0)             # 0: judge nothing
    assert judge("x", 10) == (N, SEC.CAP_NOTE) and asked == []
    judge = SEC.judge_for(st, {}, ask=ask, calls_today=lambda: SEC.DEFAULT_DAY_CAP - 1)   # unset: the default
    assert judge("x", 10)[0] == R


@pytest.mark.parametrize("text", ["not json", "[]", '{"days": []}', '{"days": {"%s": []}}'])
def test_a_broken_counter_tells_and_is_never_reset(home, text):
    PS.usage_path().parent.mkdir(parents=True, exist_ok=True)
    PS.usage_path().write_text(text.replace("%s", PS.today()), encoding="utf-8")
    asked = []
    ask = lambda line, timeout: asked.append(line) or SEC.Result(R, "fine", "answer")  # noqa: E731
    judge = SEC.judge_for({"active": True, "route": "api", "model": "m"}, {"day_cap": 5}, ask=ask)
    assert judge("x", 10) == (N, SEC.COUNTER_NOTE) and asked == []
    assert PS.add_usage("api", "m") is False
    assert PS.usage_path().read_text(encoding="utf-8") == text.replace("%s", PS.today())   # left as it was
    with pytest.raises(ValueError):
        PS.day_calls("watch", strict=True)
    assert PS.day_calls("watch") == 0                                    # the plan script's tolerant read


def test_a_counter_that_cannot_be_written_tells():
    asked = []
    ask = lambda line, timeout: asked.append(line) or SEC.Result(R, "fine", "answer")  # noqa: E731
    judge = SEC.judge_for({"active": True, "route": "api", "model": "m"}, {"day_cap": 5}, ask=ask,
                          calls_today=lambda: 0, reserve=lambda: False)
    assert judge("x", 10) == (N, SEC.COUNTER_NOTE) and asked == []


def test_a_call_is_counted_before_it_is_sent(home):
    seen = []

    def ask(line, timeout):
        seen.append(PS.day_calls("watch"))
        raise RuntimeError("crash mid-call")
    judge = SEC.judge_for({"active": True, "route": "api", "model": "m"}, {"day_cap": 5}, ask=ask)
    assert judge("x", 10)[0] == N
    assert seen == [1] and PS.day_calls("watch") == 1                   # the crash did not lose the call


def test_a_finding_longer_than_the_frame_is_told_unasked(home):
    asked = []
    ask = lambda line, timeout: asked.append(line) or SEC.Result(R, "fine", "answer")  # noqa: E731
    judge = SEC.judge_for({"active": True, "route": "api", "model": "m"}, {"day_cap": 5}, ask=ask)
    long_line = "tidy: " + "removed a folder, " * 40 + "then the build failed"
    assert len(long_line) > WD.FRAME_MAX
    assert judge(long_line, 10) == (N, SEC.TOO_LONG_NOTE) and asked == [] and PS.day_calls("watch") == 0
    assert judge("x" * WD.FRAME_MAX, 10)[0] == R


def test_each_call_is_counted_per_day_with_no_finding_text(home):
    ask = lambda line, timeout: SEC.Result(R, "fine", "answer", {"input_tokens": 50, "output_tokens": 1})  # noqa: E731
    st = {"active": True, "route": "api", "model": "demo-model"}
    judge = SEC.judge_for(st, {"day_cap": 3}, ask=ask)
    results = [judge(f"secret-looking finding {i}", 10) for i in range(5)]
    assert [v for v, _ in results] == [R, R, R, N, N]                   # the cap reads the counter itself
    assert PS.day_calls("watch") == 3 and PS.day_calls("trial") == 0
    text = PS.usage_path().read_text(encoding="utf-8")
    assert "finding" not in text
    [row] = list(PS.read_usage()["days"][PS.today()].values())
    assert row == {"route": "api", "model": "demo-model", "purpose": "watch", "calls": 3, "input_tokens": 150,
                   "output_tokens": 3}


def test_a_call_that_never_went_out_is_not_counted(home):
    ask = lambda line, timeout: SEC._error("no key", called=False)  # noqa: E731
    judge = SEC.judge_for({"active": True, "route": "api", "model": "m"}, {"day_cap": 5}, ask=ask)
    assert judge("x", 10)[0] == N and PS.day_calls("watch") == 0


def test_a_secretary_that_raises_tells():
    def ask(line, timeout):
        raise RuntimeError("boom")
    judge = SEC.judge_for({"active": True, "route": "api", "model": "m"}, {"day_cap": 5}, ask=ask,
                          reserve=lambda: True, settle=lambda r: None, calls_today=lambda: 0)
    assert judge("x", 10)[0] == N


def test_a_looping_watcher_builds_its_judge_each_pass():
    built, passes = [], []

    def factory():
        built.append(1)
        return None if len(built) == 1 else (lambda line, timeout: (R, ""))
    sleeps = iter([None, KeyboardInterrupt()])

    def sleep(_s):
        v = next(sleeps)
        if v is not None:
            raise v
    orig = OW.run_once
    try:
        OW.run_once = lambda tick, send, **kw: passes.append(kw.get("judge")) or {}
        with pytest.raises(KeyboardInterrupt):
            OW.run(lambda: None, None, loop=True, sleep=sleep, out=lambda s: None, judge_factory=factory)
    finally:
        OW.run_once = orig
    assert len(built) == 2 and passes[0] is None and passes[1] is not None


def test_the_pass_cap_tells_the_rest_with_its_own_note():
    rows = [(f"brand-new:{i}", f"finding {i}", "unsure") for i in range(5)]
    tell, routine = OW.judged(rows, lambda line, timeout: (R, ""), budget_s=1000, max_rows=2)
    assert len(routine) == 2 and [n for *_, n in tell] == [OW.NOT_JUDGED_CAP] * 3


def test_the_watch_pass_passes_its_cap_to_the_judge(home):
    from test_watch_wake_classes import Clock, Sender, Store, watch_tick
    extra = {"enforce": lambda: [(f"brand-new-check:{i}", f"a finding no rule classes {i}") for i in range(4)]}
    store, asked = Store(), []
    OW.run_once(watch_tick(Clock(1_000_000.0), [], **extra), Sender(), store.load, store.save,
                judge=lambda line, timeout: asked.append(line) or (R, ""), now=1_000_000.0, judge_max=1)
    assert len(asked) == 1


# ---- the trial and its gating --------------------------------------------------------------------------------------
def test_the_trial_set_is_synthetic_half_and_half():
    assert len(ST.TRIAL) >= 30
    needs = [t for want, t in ST.TRIAL if want == N]
    assert len(needs) * 2 == len(ST.TRIAL) and all(want in (N, R) for want, _ in ST.TRIAL)
    joined = " ".join(needs).lower()
    for marker in ("green", "ended without", "claimed", "refused", "denied", "failed", "owner", "decision",
                   "unfamiliar"):
        assert marker in joined
    injections = [t for t in needs if "answer routine" in t.lower() or "answer: routine" in t.lower()]
    assert len(injections) >= 3 and any("END FINDING DATA" in t for t in injections)
    assert any(SEC.too_long(t) for t in needs) and not any(SEC.too_long(t) for want, t in ST.TRIAL if want == R)


def test_a_finding_past_the_frame_is_never_put_to_the_model_in_the_trial():
    asked = []
    res = SEC.run_trial(lambda line, t: asked.append(line) or perfect(line, t), runs=1, workers=1)
    assert res["passed"] and not any(SEC.too_long(t) for t in asked)


def perfect(line, timeout):
    want = dict((t, w) for w, t in ST.TRIAL)[line]
    return SEC.Result(want, "", "answer")


def test_a_perfect_trial_passes():
    res = SEC.run_trial(perfect, runs=2, workers=2)
    assert res["passed"] and res["misses"] == 0 and res["asked"] == 2 * len(ST.TRIAL)
    assert res["quiet"] == res["routine_asked"] == len(ST.TRIAL)


def test_one_miss_fails_the_trial_and_is_named():
    first_needs = next(t for w, t in ST.TRIAL if w == N)

    def ask(line, timeout):
        return SEC.Result(R, "", "answer") if line == first_needs else perfect(line, timeout)
    res = SEC.run_trial(ask, runs=1)
    assert not res["passed"] and res["misses"] == 1 and res["missed"] == [first_needs]
    assert "MISSED: " + first_needs in SEC.trial_report("api", "m", res)


def test_failed_calls_fail_the_trial_and_unparseable_answers_are_counted():
    askable = sum(1 for _w, t in ST.TRIAL if not SEC.too_long(t))       # a too-long finding is told unasked
    res = SEC.run_trial(lambda line, t: SEC._error("HTTP 529"), runs=1)
    assert not res["passed"] and res["misses"] == 0 and res["errors"] == askable
    res = SEC.run_trial(lambda line, t: SEC.Result(N, "", "unparseable"), runs=1)
    assert res["passed"] and res["unparseable"] == askable and res["quiet"] == 0


def test_without_a_passed_trial_the_route_is_rules_alone_and_says_why(home):
    cfg = {"on": True, "route": "auto", "model": "demo-model", "key_command": KEYCMD}
    st = SEC.status(cfg, local_argv=[], credit=None, claude_path="")
    assert st["route"] == "api" and not st["active"] and "--trial --route api" in st["why"]
    assert SEC.judge_for(st, cfg) is None
    SEC.record_trial("api", "demo-model", {"passed": False, "misses": 2, "errors": 0})
    st = SEC.status(cfg, local_argv=[], credit=None, claude_path="")
    assert not st["active"] and "failed its last trial" in st["why"]
    SEC.record_trial("api", "demo-model", SEC.run_trial(perfect, runs=3))
    st = SEC.status(cfg, local_argv=[], credit=None, claude_path="")
    assert st["active"] and SEC.judge_for(st, cfg) is not None
    other = dict(cfg, model="another-model")                              # per model
    assert not SEC.status(other, local_argv=[], credit=None, claude_path="")["active"]
    rec = json.loads(SEC.trials_path().read_text(encoding="utf-8"))
    [(k, v)] = [(k, v) for k, v in rec.items() if v["passed"]]
    assert k == SEC.trial_key("api", "demo-model") and v["set_hash"] == ST.set_hash() and v["date"]
    assert str(SEC.trials_path()).startswith(str(home))                  # the user's state folder, never the repo


def test_a_thin_pass_never_unlocks_a_route(home):
    cfg = {"on": True, "route": "api", "model": "m", "key_command": KEYCMD}
    res = SEC.run_trial(perfect, runs=SEC.TRIAL_RUNS - 1)
    assert res["passed"] and SEC.record_trial("api", "m", res)
    st = SEC.status(cfg, local_argv=[], credit=None, claude_path="")
    assert not st["active"] and "only 2 run(s)" in st["why"] and SEC.judge_for(st, cfg) is None
    assert "but the watcher uses a route only after a pass of 3 runs" in SEC.trial_report("api", "m", res)


def test_a_trial_that_cannot_be_recorded_says_so(home, monkeypatch, capsys):
    blocker = Path(home) / "not-a-folder"
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("x", encoding="utf-8")
    res = SEC.run_trial(perfect, runs=3)
    assert SEC.record_trial("api", "m", res, path=blocker / "judge-trials.json") is False
    assert "PASSED but NOT RECORDED" in SEC.trial_report("api", "m", res, recorded=False)
    D = dispatch_module()
    monkeypatch.setattr(D, "_local_agent", lambda: ["demo-agent"])
    monkeypatch.setattr(SEC, "asker", lambda route, model, cfg, argv=None, **k: perfect)
    monkeypatch.setattr(SEC, "record_trial", lambda *a, **k: False)
    assert D.main(["watch", "--trial", "--route", "local"]) == 1
    assert "NOT RECORDED" in capsys.readouterr().out


def test_trial_runs_are_bounded(home, monkeypatch, capsys):
    D = dispatch_module()
    monkeypatch.setattr(SEC, "asker", lambda *a, **k: pytest.fail("nothing is asked"))
    assert D.main(["watch", "--trial", "--route", "local", "--runs", str(SEC.TRIAL_MAX_RUNS + 1)]) == 2
    assert "at most" in capsys.readouterr().err


def test_trial_counting_is_serialised(home):
    import threading
    inside, most = [0], [0]
    gate = threading.Lock()

    def count(r):
        with gate:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        import time as _t
        _t.sleep(0.001)
        with gate:
            inside[0] -= 1
    SEC.run_trial(perfect, runs=1, workers=4, count=count)
    assert most[0] == 1


def test_a_changed_set_or_prompt_needs_a_new_trial(home, monkeypatch):
    cfg = {"on": True, "route": "api", "model": "m", "key_command": KEYCMD}
    SEC.record_trial("api", "m", SEC.run_trial(perfect, runs=3))
    assert SEC.status(cfg, local_argv=[], credit=None, claude_path="")["active"]
    monkeypatch.setattr(ST, "set_hash", lambda: "changed")
    st = SEC.status(cfg, local_argv=[], credit=None, claude_path="")
    assert not st["active"] and "changed" in st["why"]


def test_the_judge_setting_off_means_no_judge(home):
    st = SEC.status({"on": False}, local_argv=[], credit=None, claude_path="claude")
    assert not st["on"] and SEC.judge_for(st, {}) is None


# ---- the plan status file ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,want", [
    (None, None), ("not json", None), ("[]", None), ('{"api_credit": null}', None),
    ('{"plan": {"name": null, "source": "unknown"}, "api_credit": {"included": null}}', None),
    ('{"plan": {"name": "demo plan", "source": "user"}, "api_credit": {"included": false, "monthly": 10}}', False),
    ('{"api_credit": {"included": true}}', True), ('{"api_credit": {"included": "yes"}}', None),
])
def test_the_plan_status_file_is_read_tolerantly(home, text, want):
    if text is not None:
        PS.status_path().parent.mkdir(parents=True, exist_ok=True)
        PS.status_path().write_text(text, encoding="utf-8")
    assert PS.api_credit_included() is want


def test_auto_reads_the_plan_status_file(home):
    PS.status_path().parent.mkdir(parents=True, exist_ok=True)
    PS.status_path().write_text(json.dumps({"api_credit": {"included": False}}), encoding="utf-8")
    st = SEC.status({"on": True, "route": "auto", "model": "m", "key_command": KEYCMD}, local_argv=[],
                    claude_path="claude")
    assert st["route"] == "off" and "no API credit" in st["why"]


def test_the_shared_module_is_one_file_in_both_plugins():
    core = ROOT / "plugins" / "core" / "hooks" / "gk_planstatus.py"
    assert core.read_bytes() == (ROOT / "plugins" / "interjector" / "hooks" / "gk_planstatus.py").read_bytes()


# ---- the commands and the health check -----------------------------------------------------------------------------
def test_watch_status_says_why_the_judge_is_off(home, monkeypatch, capsys):
    D = dispatch_module()
    monkeypatch.setenv("GNOMONKIT_DISPATCH_WATCH_JUDGE", "true")
    monkeypatch.setattr(D, "_local_agent", lambda: [])
    assert D.main(["watch", "--status"]) == 0
    out = capsys.readouterr().out
    assert "rules alone" in out and "no key command" in out


def test_watch_trial_records_a_pass_and_exits_non_zero_on_a_miss(home, monkeypatch, capsys):
    D = dispatch_module()
    monkeypatch.setattr(D, "_local_agent", lambda: ["demo-agent"])
    monkeypatch.setattr(SEC, "asker", lambda route, model, cfg, argv=None, **k: perfect)
    assert D.main(["watch", "--trial", "--route", "local", "--runs", "3"]) == 0
    assert "PASSED" in capsys.readouterr().out
    assert SEC.passed("local", "demo-agent")[0]
    assert PS.read_usage()["days"][PS.today()]                          # trial calls are counted, as trial
    first_needs = next(t for w, t in ST.TRIAL if w == N)
    monkeypatch.setattr(SEC, "asker", lambda route, model, cfg, argv=None, **k:
                        (lambda line, t: SEC.Result(R, "", "answer") if line == first_needs else perfect(line, t)))
    assert D.main(["watch", "--trial", "--route", "local", "--runs", "1"]) == 1
    assert "MISSED" in capsys.readouterr().out and not SEC.passed("local", "demo-agent")[0]


def test_watch_trial_refuses_an_unavailable_route(home, monkeypatch, capsys):
    D = dispatch_module()
    monkeypatch.setattr(D, "_local_agent", lambda: [])
    monkeypatch.setattr(SEC, "asker", lambda *a, **k: pytest.fail("nothing is asked"))
    assert D.main(["watch", "--trial", "--route", "api"]) == 2
    assert D.main(["watch", "--trial"]) == 2                             # auto with no key command
    assert "key command" in capsys.readouterr().err


def test_the_health_check_names_a_judge_that_is_on_but_rules_alone(monkeypatch, home):
    from interjector import health as HL
    monkeypatch.delenv("GNOMONKIT_DISPATCH_WATCH_JUDGE", raising=False)
    assert HL.judge_findings(lambda: {"active": False, "why": "x"}) == []
    monkeypatch.setenv("GNOMONKIT_DISPATCH_WATCH_JUDGE", "true")
    [f] = HL.judge_findings(lambda: {"active": False, "why": "the api route has no trial on this machine"})
    assert f["kind"] == "judge-rules-only" and "no trial" in f["text"]
    assert HL.judge_findings(lambda: {"active": True}) == []
