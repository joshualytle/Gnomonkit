"""The GitHub pace (hooks/gk_ghpace.py) and the REST form of core's simple gh writes (_work_source.rest_call).

Synthetic only: a made-up GNOMONKIT_HOME per test, fake runners and clocks, a fake `gh` for the end-to-end case.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks"), str(ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_ghpace as P  # noqa: E402
from gnomonkit_cmds import _work_source as W  # noqa: E402

LIMITED = "GraphQL: API rate limit already exceeded for user ID 1."


@pytest.fixture
def pace(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "on")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PER_MINUTE", "60")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_BURST", "2")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "100")
    monkeypatch.setattr(P, "_probe_limits", lambda cmd, kw: None)   # no real `gh api rate_limit`: a burst limit
    return tmp_path / "gk"


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def runner(answers):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        rc, err = answers.pop(0) if answers else (0, "")
        return subprocess.CompletedProcess(cmd, rc, "out" if rc == 0 else "", err)
    run.calls = calls
    return run


def test_the_copies_are_identical():
    assert (CORE / "hooks" / "gk_ghpace.py").read_bytes() == (IJ / "hooks" / "gk_ghpace.py").read_bytes()


@pytest.mark.parametrize("text", [LIMITED, "You have exceeded a secondary rate limit", "HTTP 429: Too Many Requests",
                                  "was submitted too quickly"])
def test_rate_limit_answers_are_recognised(text):
    assert P.rate_limited(text)


def test_other_failures_are_not_rate_limits():
    assert not P.rate_limited("HTTP 404: Not Found") and not P.rate_limited("")


def test_the_bucket_lets_a_burst_through_then_paces(pace):
    clock = Clock()
    said = []
    run = runner([])
    for _ in range(3):
        P.run(["gh", "issue", "view"], runner=run, clock=clock, sleep=clock.sleep, say=said.append)
    assert len(run.calls) == 3
    assert clock.t > 1000.0                       # the third call waited for a token
    assert len(said) == 1 and "paced" in said[0] and "gh issue view" in said[0]


def test_a_rate_limited_call_sets_a_cool_down_every_session_sees_and_is_retried(pace):
    clock = Clock()
    run = runner([(1, LIMITED), (0, "")])
    r = P.run(["gh", "pr", "view"], runner=run, clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert r.returncode == 0 and len(run.calls) == 2
    assert clock.t >= 1000.0 + 15 * 0.8           # waited out the first strike's cool-down
    state = json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))
    assert state["strikes"] == 0                  # the success cleared the strikes


def test_another_session_waits_out_the_cool_down(pace):
    P.strike(1000.0, rand=lambda: 0.5)            # some other session was refused just now
    clock = Clock(1001.0)
    said = []
    P.run(["gh", "issue", "list"], runner=runner([]), clock=clock, sleep=clock.sleep, say=said.append)
    assert clock.t >= 1015.0 and "rate-limited" in said[0]


def test_a_wait_past_the_most_is_not_made_and_says_not_to_loop(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "5")
    P.strike(1000.0, rand=lambda: 0.5)
    run = runner([])
    r = P.run(["gh", "issue", "list"], runner=run, clock=Clock(1000.0), sleep=lambda s: None, say=lambda s: None)
    assert run.calls == [] and r.returncode == 1
    assert "do not retry it in a loop" in r.stderr and "rate-limiting" in r.stderr


def test_calls_refused_together_count_as_one_strike(pace):
    first = P.strike(1000.0, rand=lambda: 0.5, sent=999.0)
    for _ in range(5):                                # other sessions' calls, sent before the cool-down began
        P.strike(1000.5, rand=lambda: 0.5, sent=999.5)
    state = json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))
    assert first == 15.0 and state["strikes"] == 1


def test_strikes_grow_and_stop_at_the_cap(pace):
    waits = [P.strike(1000.0, rand=lambda: 0.5) for _ in range(8)]
    assert waits[0] == 15.0 and waits[1] == 30.0 and waits[-1] == P.BACKOFF_MAX_S


def test_after_the_attempts_the_last_answer_is_returned(pace):
    clock = Clock()
    run = runner([(1, LIMITED)] * 5)
    r = P.run(["gh", "issue", "view"], runner=run, clock=clock, sleep=clock.sleep, say=lambda s: None, attempts=2)
    assert len(run.calls) == 2 and r.returncode == 1 and P.rate_limited(r.stderr)


def test_off_runs_straight(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "off")
    run = runner([(1, LIMITED)])
    P.run(["gh", "x"], runner=run, clock=Clock(), sleep=lambda s: (_ for _ in ()).throw(AssertionError("slept")))
    assert len(run.calls) == 1 and not (pace / "gh-pace.json").exists()


# ---- a merge is a priority call ------------------------------------------------------------------------------
class Busy(Clock):
    """A synthetic clock with other sessions polling: every `step` seconds of sleep, each of `sessions` routine
    callers tries to take a token, as a polling loop would. Records the time of every token that went."""

    def __init__(self, sessions=3, t=1000.0, step=0.25):
        super().__init__(t)
        self.sessions, self.step, self.taken, self.routine = sessions, step, [], 0

    def poll(self):
        for _ in range(self.sessions):
            need, _why = P.take(self.t)
            if need <= 0:
                self.taken.append(self.t)
                self.routine += 1

    def sleep(self, s):
        while s > 1e-9:
            d = min(self.step, s)
            self.t += d
            s -= d
            self.poll()

    def runner(self):
        run = runner([])
        inner = run

        def go(cmd, **kw):
            self.taken.append(self.t)                 # the priority call's own token
            return inner(cmd, **kw)
        go.calls = run.calls
        return go


def busy_queue(sessions=3):
    q = Busy(sessions)
    for _ in range(4):
        q.poll()                                      # the other sessions have emptied the bucket
    return q


def test_a_routine_call_is_starved_by_a_busy_queue(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "15")
    q = busy_queue()
    run = q.runner()
    r = P.run(["gh", "pr", "view"], runner=run, clock=q, sleep=q.sleep, say=lambda s: None)
    assert run.calls == [] and r.returncode == 1   # what a merge met before it was a priority call


@pytest.mark.parametrize("burst", ["1", "2", "10"])     # the smallest a user can set, the tests' own, the default
@pytest.mark.parametrize("sessions", [3, 10])
def test_a_merge_gets_through_a_busy_queue_within_its_limit(pace, monkeypatch, burst, sessions):
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "15")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT", "60")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_BURST", burst)
    q = busy_queue(sessions)
    start, run = q.t, q.runner()
    said = []
    r = P.run(["gh", "pr", "merge"], runner=run, clock=q, sleep=q.sleep, say=said.append, priority=True)
    assert r.returncode == 0 and len(run.calls) == 1
    assert q.t - start <= 60
    state = json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))
    assert state.get("prio") == {}                  # its mark went with its token
    before = q.routine
    q.sleep(5)
    assert q.routine > before                       # and the polling sessions are served again


def test_a_routine_call_yields_to_a_waiting_merge_but_not_to_an_expired_mark(pace):
    cfg = P.settings()
    for _ in range(2):
        P.take(1000.0, cfg)                           # the bucket (burst 2) is empty
    need, _why = P.take(1000.0, cfg, priority=True, me="merge-1")
    assert need > 0
    need, why = P.take(1001.5, cfg)                   # 1.5 tokens back: one would be the merge's
    assert need > 0 and "merge" in why
    assert P.take(1001.5, cfg, priority=True, me="merge-1")[0] == 0
    state = json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))
    assert state["prio"] == {}


def test_a_merge_that_died_holds_routine_calls_only_until_its_mark_expires(pace):
    cfg = dict(P.settings(), per_minute=6.0)          # one token every 10 s, burst 2
    for _ in range(2):
        P.take(1000.0, cfg)                            # the bucket is empty
    need, _why = P.take(1000.0, cfg, priority=True, me="gone")
    assert need == 10.0                                # it announced a 10 s wait, then never came back
    assert P.take(1012.0, cfg)[0] > 0                  # 1.2 tokens, its mark is live: the routine call yields
    assert P.take(1000.0 + need + P.PRIORITY_MARK_S + 1, cfg)[0] == 0   # expired: routine calls go again


def test_a_stale_mark_is_dropped(pace):
    cfg = P.settings()
    for far in (1e300, float("inf"), 1000.0 + P.MARK_MAX_S + 1):
        (pace / "gh-pace.json").parent.mkdir(parents=True, exist_ok=True)
        (pace / "gh-pace.json").write_text(json.dumps({"tokens": 1.0, "at": 1000.0, "prio": {"stale": far}}),
                                           encoding="utf-8")
        assert P.take(1000.0, cfg)[0] == 0, far       # one token, no live mark: the routine call goes
        assert "stale" not in json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))["prio"]


@pytest.mark.parametrize("burst", [1.0, 2.0])
def test_marks_the_bucket_cannot_cover_hold_routine_calls_by_time_not_for_tokens_that_never_come(pace, burst):
    cfg = dict(P.settings(), burst=burst)
    marks = {"m%d" % i: 1030.0 for i in range(5)}      # five merges waiting: more than the bucket can hold
    (pace / "gh-pace.json").parent.mkdir(parents=True, exist_ok=True)
    (pace / "gh-pace.json").write_text(json.dumps({"tokens": burst, "at": 1000.0, "prio": marks}), encoding="utf-8")
    need, why = P.take(1000.0, cfg)
    assert 0 < need <= P.HOLD_STEP_S and "merge" in why   # it yields, and looks again soon
    assert P.take(1031.0, cfg)[0] == 0                 # once the marks lapse, routine calls go


def test_a_priority_call_does_not_raise_the_total_rate(pace):
    cfg = P.settings()
    rate, burst = cfg["per_minute"] / 60.0, cfg["burst"]
    q = Busy(sessions=4)
    start = q.t
    run = q.runner()
    merges = []
    for _ in range(5):
        merges.append(P.run(["gh", "pr", "merge"], runner=run, clock=q, sleep=q.sleep, say=lambda s: None,
                            priority=True))
        q.sleep(3)
    window = q.t - start
    assert all(r.returncode == 0 for r in merges) and len(run.calls) == 5
    assert q.routine > 0                                       # routine calls still went
    assert len(q.taken) <= burst + rate * window + 1e-6        # every call, routine and priority, together
    # and in every stretch of the run, never more than the bucket allows
    for i, t0 in enumerate(q.taken):
        later = [t for t in q.taken[i:] if t - t0 <= 10]
        assert len(later) <= burst + rate * 10 + 1e-6


# ---- the wait settings ------------------------------------------------------------------------------------------
@pytest.fixture
def no_wait_env(pace, monkeypatch, tmp_path):
    for k in ("GNOMONKIT_GH_PACE_MAX_WAIT", "GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT",
              "CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    prof = tmp_path / "profile" / "personal.toml"
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(prof))
    return prof


def test_the_wait_caps_default_to_90_and_600(no_wait_env):
    s = P.settings()
    assert s["max_wait"] == 90.0 and s["priority_max_wait"] == 600.0
    assert s["priority_max_wait"] > P.BACKOFF_MAX_S                 # a merge outlasts the longest cool-down


def test_the_wait_caps_are_read_from_the_profile(no_wait_env):
    no_wait_env.parent.mkdir(parents=True)
    no_wait_env.write_text("[github]\npace_max_wait = 180\npace_priority_max_wait = 900\n", encoding="utf-8")
    s = P.settings()
    assert s["max_wait"] == 180.0 and s["priority_max_wait"] == 900.0


def test_the_profile_in_the_default_place_is_read(no_wait_env, monkeypatch, pace):
    monkeypatch.delenv("GNOMONKIT_PERSONAL_PROFILE")
    pace.mkdir(parents=True, exist_ok=True)
    (pace / "personal.toml").write_text("[github]\npace_max_wait = 45\n", encoding="utf-8")
    assert P.settings()["max_wait"] == 45.0


def test_the_environment_wins_over_the_profile(no_wait_env, monkeypatch):
    no_wait_env.parent.mkdir(parents=True)
    no_wait_env.write_text("[github]\npace_max_wait = 180\n", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "240")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT", "1200")
    s = P.settings()
    assert s["max_wait"] == 240.0 and s["priority_max_wait"] == 1200.0


@pytest.mark.parametrize("text", ["[github\npace_max_wait = 5", "[github]\npace_max_wait = 'soon'\n",
                                  "[github]\npace_max_wait = -3\n", "github = 4\n"])
def test_a_profile_value_that_does_not_fit_gives_the_default(no_wait_env, text):
    no_wait_env.parent.mkdir(parents=True)
    no_wait_env.write_text(text, encoding="utf-8")
    assert P.settings()["max_wait"] == 90.0


def test_the_raised_cap_is_honoured(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "40")
    P.strike(1000.0, rand=lambda: 0.5)            # a 15 s cool-down: more than 15, less than 40
    clock = Clock(1000.0)
    run = runner([])
    r = P.run(["gh", "issue", "list"], runner=run, clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert r.returncode == 0 and len(run.calls) == 1


# ---- the refusal says how long, and how to wait that long ------------------------------------------------------
def test_the_refusal_names_the_wait_and_the_command_that_waits_that_long(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "5")
    P.strike(1000.0, rand=lambda: 0.5)
    r = P.run(["gh", "issue", "list"], runner=runner([]), clock=Clock(1000.0), sleep=lambda s: None,
              say=lambda s: None)
    assert "would have had to wait 15 s in all" in r.stderr
    assert "set GNOMONKIT_GH_PACE_MAX_WAIT=%d for one run" % (15 + P.REFUSAL_MARGIN_S) in r.stderr
    assert sys.executable not in r.stderr and "do not retry it in a loop" in r.stderr   # no interpreter path


def test_a_merge_refusal_names_the_priority_setting_and_the_merge_command():
    text = P.refusal(600.0, 40.0, 600.0, priority=True, argv=["dispatch.py", "merge", "9"])
    assert "would have had to wait 640 s in all" in text
    assert "GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT=%d " % (640 + P.REFUSAL_MARGIN_S) in text
    assert text.rstrip().endswith("do not retry it in a loop.") and "dispatch.py merge 9" in text
    assert "for one run of the same command;" in P.refusal(1, 2, 3, argv=["-c"])
    own = P.refusal(10.0, 20.0, 10.0, own_limit=True)
    assert "its own time limit" in own and "MAX_WAIT=" not in own


def test_the_refusal_never_echoes_free_text_from_the_command_line():
    secret = "".join(["a private ", "note body"])
    text = P.refusal(0.0, 200.0, 90.0, argv=["gnomonkit.py", "work", "note", "12", "--body", secret])
    assert secret not in text and "gnomonkit.py work note 12 ..." in text
    text = P.refusal(0.0, 200.0, 90.0, argv=["gnomonkit.py", "work", "a long free text title here"])
    assert "free text" not in text and "gnomonkit.py work ..." in text
    folder = "/".join(["", "srv", "someone", "tools"])          # a made-up folder, built from fragments
    text = P.refusal(0.0, 200.0, 90.0, argv=[folder + "/dispatch.py", "merge", "Some-Title", "9"])
    assert "someone" not in text and "Some-Title" not in text and "`dispatch.py merge ...`" in text


def test_a_merge_that_gives_up_takes_its_mark_away(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT", "5")
    P.strike(1000.0, rand=lambda: 0.5)
    r = P.run(["gh", "pr", "merge"], runner=runner([]), clock=Clock(1000.0), sleep=lambda s: None,
              say=lambda s: None, priority=True)
    assert r.returncode == 1 and "GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT=" in r.stderr
    state = json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))
    assert not state.get("prio")


# ---- dispatch's gh wrapper keeps the setting ----------------------------------------------------------------------
@pytest.fixture
def roles_gh(pace, monkeypatch):
    if str(IJ) not in sys.path:
        sys.path.insert(0, str(IJ))
    from interjector import roles as R
    seen = []

    def fake_run(cmd, runner=None, max_wait=None, priority=False, **kw):
        s = P.settings()
        seen.append(max_wait if max_wait is not None else s["priority_max_wait" if priority else "max_wait"])
        return subprocess.CompletedProcess(cmd, 0, "{}", "")
    monkeypatch.setattr(sys.modules["gk_ghpace"], "run", fake_run)
    monkeypatch.setenv("GNOMONKIT_GH_CMD", json.dumps(["gh"]))
    return R, seen


def test_the_wait_setting_is_not_cut_to_the_call_time_limit(roles_gh, monkeypatch):
    R, seen = roles_gh
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "180")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT", "700")
    assert R.gh(["pr", "view", "9"])[0] == 0
    R.gh(["pr", "list"], timeout=120)
    R.gh(["pr", "list"], timeout=10)                  # a hook's short limit is kept
    R.gh(["pr", "merge", "9"], timeout=300, priority=True)
    R.gh(["pr", "view", "9"], priority=True)
    assert seen == [180.0, 120, 10, 700.0, 700.0]


# ---- REST for the simple writes ------------------------------------------------------------------------------
class Api:
    """Records the `gh api` calls a rest_call makes, with the JSON it sent."""

    def __init__(self, answers=None):
        self.calls, self.sent, self.answers = [], [], list(answers or [])

    def __call__(self, args):
        self.calls.append(args)
        if "--input" in args:
            self.sent.append(json.loads(Path(args[args.index("--input") + 1]).read_text(encoding="utf-8")))
        return self.answers.pop(0) if self.answers else "{}"


def body(tmp_path, text="a synthetic body"):
    f = tmp_path / "body.md"
    f.write_text(text, encoding="utf-8")
    return str(f)


def test_a_comment_goes_as_rest_and_answers_with_its_url(tmp_path):
    api = Api(['{"html_url": "https://github.com/example-org/demo/issues/4#issuecomment-1"}'])
    out = W.rest_call(["issue", "comment", "4", "--repo", "example-org/demo", "--body-file", body(tmp_path)])(api)
    assert api.calls[0][:4] == ["api", "-X", "POST", "repos/example-org/demo/issues/4/comments"]
    assert api.sent == [{"body": "a synthetic body"}] and out.strip().endswith("#issuecomment-1")


def test_close_create_and_labels_go_as_rest(tmp_path):
    api = Api()
    W.rest_call(["issue", "close", "7", "--repo", "example-org/demo"])(api)
    assert api.calls[-1][:4] == ["api", "-X", "PATCH", "repos/example-org/demo/issues/7"]
    assert api.sent[-1] == {"state": "closed"}
    api = Api(['{"html_url": "https://github.com/example-org/demo/issues/9"}'])
    out = W.rest_call(["issue", "create", "--repo", "example-org/demo", "--title", "T", "--body-file", body(tmp_path),
                       "--label", "gk:work,gk:open"])(api)
    assert api.sent == [{"title": "T", "body": "a synthetic body", "labels": ["gk:work", "gk:open"]}]
    assert out.strip() == "https://github.com/example-org/demo/issues/9"
    api = Api([json.dumps([{"name": "a", "color": "fff", "id": 1}])])
    out = W.rest_call(["label", "list", "--repo", "example-org/demo", "--limit", "500", "--json", "name"])(api)
    assert json.loads(out) == [{"name": "a"}] and "&" not in " ".join(api.calls[0])


@pytest.mark.parametrize("said", ['gh api failed: Validation Failed (HTTP 422) {"code":"already_exists"}',
                                  "gh api failed: gh: Validation Failed (HTTP 422)"])
def test_a_label_that_exists_reads_as_gh_says_it(tmp_path, said):
    def api(args):
        raise W.GhError(said)
    with pytest.raises(W.GhError) as e:
        W.rest_call(["label", "create", "gk:x", "--repo", "example-org/demo", "--color", "fff",
                     "--description", "d"])(api)
    assert "already exists" in str(e.value).lower()


@pytest.mark.parametrize("args", [
    ["issue", "create", "--repo", "example-org/demo", "--title", "T", "--body-file", "f", "--milestone", "M"],
    ["issue", "close", "7"],                                   # no repository: gh picks it from the folder
    ["issue", "view", "7", "--repo", "example-org/demo", "--json", "title"],
    ["label", "list", "--repo", "example-org/demo", "--json", "name,id"],
    ["issue", "edit", "7", "--repo", "example-org/demo", "--add-label", "x"],
])
def test_anything_else_is_left_to_gh(args):
    assert W.rest_call(args) is None


def test_core_work_commands_write_through_rest_while_graphql_is_rate_limited(tmp_path, monkeypatch, capsys):
    import fake_gh
    fake = fake_gh.install(tmp_path / "gh")
    fake.repo("example-org/work-notes", labels=("gk:work", "gk:open"))
    fake.issue("example-org/work-notes", 1, "A synthetic item", labels=["gk:work", "gk:open"])
    import os
    monkeypatch.setenv("PATH", str(fake.bindir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_GH_DIR", str(fake.folder))
    fake.fail("graphql-limit")
    W.gh(["issue", "comment", "1", "--repo", "example-org/work-notes", "--body-file", body(tmp_path)])
    W.gh(["issue", "close", "1", "--repo", "example-org/work-notes"])
    assert fake.get("example-org/work-notes", 1)["state"] == "CLOSED"
    assert [c["rest"] for c in fake.calls()] == [True, True]
    with pytest.raises(W.GhError) as e:                      # a read with no REST form still meets the limit
        W.gh(["issue", "view", "1", "--repo", "example-org/work-notes", "--json", "title"])
    assert "rate limit" in str(e.value)
