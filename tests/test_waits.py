"""`gnomonkit wait-ci`, `pr-status` and `wait-job` (#961, #963): wait once, answer once.

No network: GitHub is a fake `gh` function answering synthetic pull requests, runs and logs; the clock and the
sleep are fakes too, so a wait of an hour runs in no time and the number of looks is counted. Queue tests use
their own GNOMONKIT_HOME (test_job_queue's fixture).
"""
import io
import json
import sys

import pytest

from test_job_queue import GB, Q, cfg, job  # noqa: F401 - home is the autouse fixture
from test_job_queue import home  # noqa: F401

from gnomonkit_cmds import _work_source as W  # noqa: E402
from gnomonkit_cmds import waits as WT  # noqa: E402

REPO = "example-org/demo-repo"
URL = "https://github.com/%s/pull/7" % REPO


def run_check(name, status="COMPLETED", conclusion="SUCCESS", job_id=None):
    url = "https://github.com/%s/actions/runs/11/job/%s" % (REPO, job_id) if job_id else "https://ci.example.test/x"
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion if
            status == "COMPLETED" else "", "detailsUrl": url}


def pr(checks, head="a" * 40, merge="MERGEABLE", state="CLEAN", **kw):
    d = {"number": 7, "url": URL, "state": "OPEN", "isDraft": False, "headRefOid": head, "headRefName": "feat/x",
         "baseRefName": "main", "mergeable": merge, "mergeStateStatus": state, "reviewDecision": "",
         "statusCheckRollup": checks}
    d.update(kw)
    return d


class FakeGh:
    """Answers `gh pr view` from a list of looks (the last one repeats), `gh pr list` and job logs."""

    def __init__(self, looks, logs=None, stacked=()):
        self.looks, self.logs, self.stacked, self.calls = list(looks), logs or {}, list(stacked), []

    def json(self, args):
        self.calls.append(list(args))
        if args[:2] == ["pr", "view"]:
            look = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
            if isinstance(look, Exception):
                raise look
            return look
        if args[:2] == ["pr", "list"]:
            return [{"number": n} for n in self.stacked]
        if args[:2] == ["run", "view"]:
            look = self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]
            return look
        raise AssertionError("unexpected gh call %r" % (args,))

    def text(self, args):
        self.calls.append(list(args))
        assert args[0] == "api" and args[1].endswith("/logs"), args
        for job_id, log in self.logs.items():
            if "/jobs/%s/" % job_id in args[1]:
                return log
        raise W.GhError("HTTP 404: log gone", "not-found")


class Clock:
    def __init__(self):
        self.t, self.sleeps = 1000.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def _wait(fake, clock, **kw):
    said = []
    a = WT.wait_pr(kw.pop("pr", 7), kw.pop("repo", None), gh=fake.json, gh_text=fake.text, clock=clock,
                   sleep=clock.sleep, say=said.append, **kw)
    return a, said


PYTEST_LOG = "\n".join([
    "2026-01-02T03:04:05.0000000Z ============ short test summary info ============",
    "2026-01-02T03:04:05.0000000Z FAILED tests/test_alpha.py::test_one - assert 1 == 2",
    "2026-01-02T03:04:05.0000000Z FAILED tests/test_alpha.py::test_two[case-b] - KeyError",
    "2026-01-02T03:04:05.0000000Z ========= 2 failed, 40 passed in 3.21s =========",
    "2026-01-02T03:04:06.0000000Z ##[error]Process completed with exit code 1.",
])


# ---- wait-ci -------------------------------------------------------------------------------------------------
def test_waits_without_a_turn_and_answers_green_once():
    fake = FakeGh([pr([run_check("tests", "IN_PROGRESS")]), pr([run_check("tests", "IN_PROGRESS")]),
                   pr([run_check("tests"), run_check("lint")])])
    clock = Clock()
    a, said = _wait(fake, clock)
    assert a["verdict"] == "green" and WT.exit_code(a) == 0
    assert [c[:2] for c in fake.calls] == [["pr", "view"]] * 4       # one call per look, no log read
    assert clock.sleeps == [WT.DEFAULT_INTERVAL_S] * 2 + [WT.CONFIRM_S]  # at once, paced, then one confirming look
    out = WT.text(a)
    assert out.splitlines()[0] == "PR #7 at aaaaaaaaaaaa: green (2 check(s) passed)"
    assert "merge: mergeable" in out


def test_never_looks_more_than_once_a_minute():
    fake = FakeGh([pr([run_check("tests", "QUEUED")]), pr([run_check("tests")])])
    clock = Clock()
    _wait(fake, clock, interval=5)
    assert clock.sleeps == [WT.LEAST_INTERVAL_S, WT.CONFIRM_S]


# ---- review must-fix 1: green only once GitHub has settled the pull request ---------------------------------------
def test_a_green_while_github_has_not_worked_out_the_merge_state_is_not_final():
    fake = FakeGh([pr([run_check("tests")], merge="UNKNOWN", state="UNKNOWN"),
                   pr([run_check("tests")], merge="UNKNOWN", state="UNKNOWN"),
                   pr([run_check("tests")])])
    clock = Clock()
    a, _ = _wait(fake, clock)
    assert a["verdict"] == "green" and len(fake.calls) == 4         # UNKNOWN twice, then green twice
    assert WT.verdict([{"name": "t", "state": "ok", "skipped": False}],
                      pr([], merge="UNKNOWN", state="UNKNOWN")) == "not final"


def test_a_green_merge_state_unknown_until_the_time_limit_never_exits_0():
    fake = FakeGh([pr([run_check("tests")], merge="UNKNOWN", state="UNKNOWN")])
    a, _ = _wait(fake, Clock(), timeout_s=10 * 60)
    assert a["gave_up"] and WT.exit_code(a) == 2 and "not final" in WT.text(a)


def test_one_fast_check_on_a_just_pushed_head_is_not_green_alone():
    """A required workflow whose check run does not exist yet: the first look shows only the fast check."""
    fake = FakeGh([pr([run_check("lint")]),
                   pr([run_check("lint"), run_check("tests", "QUEUED")]),
                   pr([run_check("lint"), run_check("tests", conclusion="FAILURE")])])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "failed" and WT.exit_code(a) == 1


def test_passed_checks_github_still_blocks_with_no_review_asked_are_not_green():
    fake = FakeGh([pr([run_check("tests")], state="BLOCKED")])
    clock = Clock()
    a, _ = _wait(fake, clock)
    assert a["verdict"] == "blocked" and WT.exit_code(a) == 2
    assert clock.t - 1000.0 >= WT.BLOCKED_SETTLE_S and "may not have reported" in WT.text(a)


def test_blocked_only_for_a_review_is_still_green():
    fake = FakeGh([pr([run_check("tests")], state="BLOCKED", reviewDecision="REVIEW_REQUIRED")])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "green" and "blocked by a required check or review" in WT.text(a)


# ---- delta review must-fix: a conflicting pull request answers at once, never green ---------------------------------
@pytest.mark.parametrize("checks", [[run_check("tests")], []], ids=["checks-passed", "no-checks"])
@pytest.mark.parametrize("fields", [{"merge": "CONFLICTING", "state": "DIRTY"}, {"merge": "CONFLICTING", "state": ""},
                                    {"merge": "UNKNOWN", "state": "DIRTY"}], ids=["both", "mergeable", "state"])
def test_a_conflicting_pull_request_is_answered_on_the_first_look_and_is_not_green(checks, fields):
    fake = FakeGh([pr(checks, **fields)])
    clock = Clock()
    a, _ = _wait(fake, clock)
    assert a["verdict"] == "conflict" and WT.exit_code(a) == WT.EXIT_FAILED
    assert clock.sleeps == [] and len(fake.calls) == 1
    assert "CONFLICTS with its base branch" in WT.text(a).splitlines()[0]


def test_a_conflict_still_names_a_failed_check():
    fake = FakeGh([pr([run_check("tests", conclusion="FAILURE", job_id=8)], merge="CONFLICTING", state="DIRTY")],
                  logs={"8": "FAILED tests/t.py::test_x\n"})
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "conflict" and "tests: tests/t.py::test_x" in WT.text(a)


def test_green_waiting_only_for_a_review_says_so():
    fake = FakeGh([pr([run_check("tests")], state="BLOCKED", reviewDecision="REVIEW_REQUIRED")])
    a, _ = _wait(fake, Clock())
    assert "waiting for a review" in WT.text(a).splitlines()[0]


# ---- review must-fix 2: skipped is not passed -----------------------------------------------------------------------
def test_a_rollup_of_only_skipped_or_neutral_checks_is_nothing_ran():
    fake = FakeGh([pr([run_check("tests", conclusion="SKIPPED"), run_check("lint", conclusion="NEUTRAL")],
                      state="DRAFT", isDraft=True)])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "nothing ran" and WT.exit_code(a) == WT.EXIT_NOTHING_RAN != 0
    assert "NOTHING RAN" in WT.text(a) and "passed" not in WT.text(a).splitlines()[0]


def test_skipped_checks_are_counted_apart_in_a_green():
    fake = FakeGh([pr([run_check("tests"), run_check("docs", conclusion="SKIPPED")])])
    a, _ = _wait(fake, Clock())
    assert WT.text(a).splitlines()[0].endswith("green (1 check(s) passed, 1 skipped)")


# ---- the review's smaller points ------------------------------------------------------------------------------------
def test_a_passing_network_failure_is_tried_again_and_a_third_in_a_row_ends_the_wait():
    blip = W.GhError("gh did not answer within 60 s (offline?)", "offline")
    fake = FakeGh([blip, blip, pr([run_check("tests")])])
    a, said = _wait(fake, Clock())
    assert a["verdict"] == "green" and sum("a look failed" in s for s in said) == 2
    with pytest.raises(W.GhError):
        _wait(FakeGh([blip, blip, blip, pr([run_check("tests")])]), Clock())
    with pytest.raises(W.GhError):
        _wait(FakeGh([W.GhError("not logged in", "auth"), pr([run_check("tests")])]), Clock())


def test_a_failure_whose_log_names_nothing_says_so():
    fake = FakeGh([pr([run_check("tests", conclusion="FAILURE", job_id=5)])], logs={"5": "building\nstep done\n"})
    a, _ = _wait(fake, Clock())
    assert "no failing test names or error lines found in its log" in WT.text(a)
    fake = FakeGh([pr([run_check("tests", conclusion="FAILURE", job_id=6)])], logs={"6": ""})
    a, _ = _wait(fake, Clock())
    assert "log not read (the log is empty or has expired)" in WT.text(a)


def test_a_numbered_list_is_test_names_only_after_the_runners_failing_line():
    tests, _ = WT.failing_tests("1) Run actions/checkout\n2) Set up job\n")
    assert tests == []
    tests, _ = WT.failing_tests("  3 passing\n  1 failing\n\n  1) parser\n       reads a header:\n")
    assert tests == ["parser"]


def test_a_failure_names_the_check_and_its_failing_tests_not_the_log():
    fake = FakeGh([pr([run_check("tests (1)", conclusion="FAILURE", job_id=501), run_check("lint")],
                      state="BLOCKED")], logs={"501": PYTEST_LOG})
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "failed" and WT.exit_code(a) == 1
    out = WT.text(a)
    assert "FAILED: tests (1)" in out
    assert "tests/test_alpha.py::test_one, tests/test_alpha.py::test_two[case-b]" in out
    assert "40 passed" not in out                                               # the log itself is not printed
    assert "merge: not mergeable: blocked by a required check or review" in out
    logs = [c for c in fake.calls if c[0] == "api"]
    assert logs == [["api", "repos/%s/actions/jobs/501/logs" % REPO]]          # the repository from the PR's URL


def test_a_log_without_test_names_gives_its_error_lines():
    fake = FakeGh([pr([run_check("build", conclusion="FAILURE", job_id=9)])],
                  logs={"9": "2026-01-02T03:04:05Z ##[error]cannot find module 'left-pad'\n"})
    a, _ = _wait(fake, Clock())
    assert "build: cannot find module 'left-pad'" in WT.text(a)


def test_a_masked_error_line_that_only_gives_the_exit_code_comes_with_the_lines_before_it():
    log = "\n".join(["2026-01-02T03:04:05Z ***[group]Run python3 scripts/check.py",
                     "2026-01-02T03:04:05Z ***[endgroup]",
                     "2026-01-02T03:04:06Z abc123: trailers/notes-mismatch",
                     "2026-01-02T03:04:06Z A commit that bumps a version also adds its notes file.",
                     "2026-01-02T03:04:06Z ***[error]Process completed with exit code 1."])
    tests, errors = WT.failing_tests(log)
    assert tests == [] and errors == ["abc123: trailers/notes-mismatch / A commit that bumps a version also adds its "
                                      "notes file. / Process completed with exit code 1."]


def test_pr_status_reads_a_failed_checks_log_while_others_still_run():
    fake = FakeGh([pr([run_check("gates", conclusion="FAILURE", job_id=31), run_check("tests", "IN_PROGRESS")])],
                  logs={"31": "##[error]denylist hit in docs/a.md\n"})
    a = WT.pr_status(7, None, gh=fake.json, gh_text=fake.text, say=lambda s: None)
    assert "gates: denylist hit in docs/a.md" in WT.text(a)


def test_an_unreadable_log_is_said_and_the_answer_still_comes():
    fake = FakeGh([pr([run_check("tests", conclusion="FAILURE", job_id=77)])])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "failed" and "log not read" in WT.text(a)


def test_a_push_during_the_wait_waits_for_the_new_heads_checks():
    fake = FakeGh([pr([run_check("tests", "IN_PROGRESS")], head="a" * 40),
                   pr([run_check("tests", "IN_PROGRESS")], head="b" * 40),
                   pr([run_check("tests")], head="b" * 40)])
    a, said = _wait(fake, Clock())
    assert a["verdict"] == "green" and a["head"] == "b" * 12
    assert any("head moved" in s for s in said) and "head moved during the wait" in WT.text(a)


def test_gives_up_at_its_time_limit_and_says_so():
    fake = FakeGh([pr([run_check("slow-suite", "IN_PROGRESS")])])
    clock = Clock()
    a, _ = _wait(fake, clock, timeout_s=10 * 60)
    assert a["gave_up"] and WT.exit_code(a) == 2
    assert "gave up after" in WT.text(a) and "slow-suite" in WT.text(a)
    assert clock.t - 1000.0 <= 10 * 60


def test_giving_up_after_refused_looks_still_names_what_the_last_good_look_saw():
    limited = W.GhError("gh pr view: GitHub's rate limit refused the request", "rate-limit")
    fake = FakeGh([pr([run_check("tests (shard 1)", "IN_PROGRESS"), run_check("lint")]), limited])
    a, _ = _wait(fake, Clock(), timeout_s=30 * 60)
    assert a["gave_up"] and WT.exit_code(a) == 2 and a["pr"] == 7
    assert "1 check(s) still pending (tests (shard 1))" in WT.text(a)
    assert "unknown" not in WT.text(a) and "last look that GitHub answered" in WT.text(a)


def test_a_rate_limited_look_backs_off_and_does_not_end_the_wait():
    limited = W.GhError("gh pr view: GitHub's rate limit refused the request", "rate-limit")
    fake = FakeGh([limited, limited, pr([run_check("tests")])])
    clock = Clock()
    a, said = _wait(fake, clock)
    assert a["verdict"] == "green"
    assert clock.sleeps == [WT.DEFAULT_INTERVAL_S * 2, WT.DEFAULT_INTERVAL_S * 4, WT.CONFIRM_S]
    assert sum("rate limit" in s for s in said) == 2


def test_the_paces_own_refusal_counts_as_a_rate_limit():
    paced = W.GhError("gh pr view failed: gnomonkit: GitHub is rate-limiting this machine's calls", "failed")
    assert WT.limited(paced)
    assert not WT.limited(W.GhError("HTTP 404: Not Found", "not-found"))


def test_any_other_refusal_ends_the_wait_with_an_error_code():
    fake = FakeGh([W.GhError("no pull requests found for branch", "not-found")])
    with pytest.raises(W.GhError):
        _wait(fake, Clock())


def test_a_head_with_no_checks_is_answered_after_a_grace_period():
    fake = FakeGh([pr([])])
    clock = Clock()
    a, _ = _wait(fake, clock)
    assert a["verdict"] == "no checks" and WT.exit_code(a) == 2
    assert clock.t - 1000.0 >= WT.NO_CHECKS_GRACE_S


def test_a_status_context_counts_as_a_check():
    checks = WT.checks_of([{"__typename": "StatusContext", "context": "ci/legacy", "state": "PENDING"},
                           {"__typename": "StatusContext", "context": "ci/other", "state": "ERROR"}])
    assert [c["state"] for c in checks] == ["pending", "failed"]


def test_a_merged_pull_request_ends_the_wait():
    merged = pr([run_check("tests", "IN_PROGRESS")], state="UNKNOWN")
    merged["state"] = "MERGED"
    clock = Clock()
    a, _ = _wait(FakeGh([merged]), clock)
    assert clock.sleeps == []
    assert a["merge"] == "already merged"


# ---- superseded and cancelled runs on one head (#980) ----------------------------------------------------------
def gh_run(name, run_id, job_id, conclusion="SUCCESS", status="COMPLETED", workflow="CI", started=None):
    """A check run as GitHub's rollup gives it: its workflow, its run and job in the link, and when it started
    (a job that never started has the zero time)."""
    return {"__typename": "CheckRun", "name": name, "workflowName": workflow, "status": status,
            "conclusion": conclusion if status == "COMPLETED" else "",
            "startedAt": started if started is not None else "2026-01-02T03:%02d:00Z" % (run_id % 60),
            "detailsUrl": "https://github.com/%s/actions/runs/%d/job/%d" % (REPO, run_id, job_id)}


NEVER = "0001-01-01T00:00:00Z"


def test_a_cancelled_run_replaced_by_a_newer_passing_run_of_the_same_check_is_green():
    rollup = [gh_run("leak gates", 21, 210, "CANCELLED"), gh_run("gates", 21, 211, "CANCELLED"),
              gh_run("tests (shard ${{ matrix.shard }})", 21, 212, "CANCELLED", started=NEVER),
              gh_run("leak gates", 22, 220), gh_run("gates", 22, 221),
              gh_run("tests (shard 1)", 22, 222), gh_run("tests (shard 2)", 22, 223)]
    fake = FakeGh([pr(rollup)])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "green" and WT.exit_code(a) == 0
    assert sorted(c["name"] for c in a["checks"]) == ["gates", "leak gates", "tests (shard 1)", "tests (shard 2)"]
    assert not [c for c in fake.calls if c[0] == "api"]                          # no log read for anything
    assert WT.text(a).splitlines()[0] == "PR #7 at aaaaaaaaaaaa: green (4 check(s) passed)"


def test_only_the_newest_run_of_a_check_counts_whatever_the_order_in_the_rollup():
    older_failed, newer_ok = gh_run("tests", 30, 300, "FAILURE"), gh_run("tests", 31, 310)
    for rollup in ([older_failed, newer_ok], [newer_ok, older_failed]):
        assert [c["state"] for c in WT.checks_of(rollup)] == ["ok"]
    assert [c["state"] for c in WT.checks_of([gh_run("tests", 30, 300), gh_run("tests", 31, 310, "FAILURE")])] \
        == ["failed"]
    # A newer run still going makes the check pending, not the older cancelled one.
    assert [c["state"] for c in WT.checks_of([gh_run("tests", 30, 300, "CANCELLED"),
                                              gh_run("tests", 31, 310, status="IN_PROGRESS")])] == ["pending"]


def test_a_check_whose_newest_run_is_cancelled_is_cancelled_not_failed_and_no_log_is_read():
    rollup = [gh_run("leak gates", 40, 400), gh_run("gates", 40, 401, "CANCELLED"),
              gh_run("tests (shard ${{ matrix.shard }})", 40, 402, "CANCELLED", started=NEVER)]
    fake = FakeGh([pr(rollup)])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "cancelled" and WT.exit_code(a) != 0
    out = WT.text(a)
    assert out.splitlines()[0].startswith("PR #7 at aaaaaaaaaaaa: CANCELLED: gates")
    assert "FAILED" not in out
    assert not [c for c in fake.calls if c[0] == "api"]                          # never a log read, never a 404
    p = WT.pr_status(7, None, gh=FakeGh([pr(rollup)]).json, gh_text=fake.text, say=lambda s: None)
    assert p["verdict"] == "cancelled" and WT.exit_code(p) == WT.exit_code(a)


def test_a_failed_check_with_a_cancelled_one_is_failed_and_names_both():
    rollup = [gh_run("tests", 50, 500, "FAILURE"), gh_run("gates", 50, 501, "CANCELLED")]
    fake = FakeGh([pr(rollup)], logs={"500": PYTEST_LOG})
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "failed" and WT.exit_code(a) == WT.EXIT_FAILED
    first = WT.text(a).splitlines()[0]
    assert "FAILED: tests" in first and "cancelled: gates" in first
    assert [c for c in fake.calls if c[0] == "api"] == [["api", "repos/%s/actions/jobs/500/logs" % REPO]]


def test_a_failed_job_that_never_started_has_no_log_read():
    fake = FakeGh([pr([gh_run("deploy", 60, 600, "FAILURE", started=NEVER)])])
    a, _ = _wait(fake, Clock())
    assert a["verdict"] == "failed"
    assert not [c for c in fake.calls if c[0] == "api"]
    assert "log not read" not in WT.text(a) and "404" not in WT.text(a)


def test_one_workflow_run_with_a_cancelled_job_is_cancelled():
    run = {"databaseId": 12, "name": "CI", "status": "COMPLETED", "conclusion": "CANCELLED", "headSha": "c" * 40,
           "url": "https://github.com/%s/actions/runs/12" % REPO,
           "jobs": [{"name": "unit", "status": "COMPLETED", "conclusion": "CANCELLED", "databaseId": 601,
                     "startedAt": NEVER},
                    {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS", "databaseId": 602}]}
    fake = FakeGh([run])
    clock = Clock()
    a = WT.wait_run(12, None, gh=fake.json, gh_text=fake.text, clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert a["verdict"] == "cancelled" and WT.exit_code(a) != 0
    assert not [c for c in fake.calls if c[0] == "api"]


def test_wait_ci_only_reads():
    """It never re-runs, starts or cancels a workflow, and never merges: every call it can make is a read."""
    import inspect
    src = inspect.getsource(WT)
    for word in ('"run", "rerun"', '"run", "cancel"', '"pr", "merge"', '"workflow", "run"', '"-X"',
                 "--method", '"POST"'):
        assert word not in src


def test_one_workflow_run_can_be_waited_for():
    run = {"databaseId": 11, "name": "CI", "status": "COMPLETED", "conclusion": "FAILURE", "headSha": "c" * 40,
           "url": "https://github.com/%s/actions/runs/11" % REPO,
           "jobs": [{"name": "unit", "status": "COMPLETED", "conclusion": "FAILURE", "databaseId": 501},
                    {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS", "databaseId": 502}]}
    fake = FakeGh([dict(run, status="IN_PROGRESS"), run], logs={"501": PYTEST_LOG})
    clock = Clock()
    a = WT.wait_run(11, None, gh=fake.json, gh_text=fake.text, clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert a["verdict"] == "failed" and "unit: tests/test_alpha.py::test_one" in WT.text(a)
    assert WT.text(a).startswith("run 11 at cccccccccccc: FAILED: unit")


# ---- failing test names ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("line,name", [
    ("FAILED tests/test_b.py::TestX::test_y - boom", "tests/test_b.py::TestX::test_y"),
    ("ERROR tests/test_c.py::test_setup", "tests/test_c.py::test_setup"),
    ("FAIL: test_parse (pkg.tests.test_mod.ParseTests)", "pkg.tests.test_mod.ParseTests.test_parse"),
    ("    --- FAIL: TestRoundTrip (0.01s)", "TestRoundTrip"),
    ("  \u2715 renders the empty state (12 ms)", "renders the empty state"),
    (" FAIL  src/widget.test.tsx", "src/widget.test.tsx"),
])
def test_failing_test_names_from_the_common_runners(line, name):
    tests, _ = WT.failing_tests("2026-01-02T03:04:05.1234567Z " + line)
    assert tests == [name]


def test_failing_test_names_are_capped_and_deduplicated():
    log = "\n".join("FAILED tests/t.py::test_%d" % (i % 15) for i in range(40))
    tests, _ = WT.failing_tests(log)
    assert len(tests) == WT.MAX_TESTS and len(set(tests)) == len(tests)


# ---- pr-status ---------------------------------------------------------------------------------------------------
def test_pr_status_answers_now_with_reviews_and_stacked_pull_requests():
    fake = FakeGh([pr([run_check("tests", "IN_PROGRESS"), run_check("lint")], state="BEHIND",
                      reviewDecision="CHANGES_REQUESTED")], stacked=[8, 9])
    a = WT.pr_status(7, None, gh=fake.json, gh_text=fake.text, say=lambda s: None)
    out = WT.text(a)
    assert "1 of 2 check(s) still running (tests)" in out
    assert "merge: not mergeable: behind its base branch (update it)" in out and a["behind"]
    assert "review: changes requested" in out and "stacked on it: #8, #9" in out
    assert ["pr", "list", "--base", "feat/x", "--state", "open", "--json", "number", "--repo", REPO] in fake.calls
    assert not any(c[0] == "api" for c in fake.calls)              # no log read while checks still run


def test_pr_status_json_is_machine_readable(capsys, monkeypatch):
    fake = FakeGh([pr([run_check("tests")])])
    monkeypatch.setattr(W, "gh_json", lambda args, **kw: fake.json(args))
    monkeypatch.setattr(W, "gh", lambda args, **kw: fake.text(args))
    import argparse
    rc = WT.cmd_pr_status(argparse.Namespace(pr="7", repo=REPO, json=True))
    d = json.loads(capsys.readouterr().out)
    assert rc == 0 and d["verdict"] == "green" and d["stacked"] == []


@pytest.mark.parametrize("fields,want", [
    ({"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}, "not mergeable: conflicts with its base branch"),
    ({"isDraft": True}, "not mergeable: a draft"),
    ({"mergeable": "UNKNOWN", "mergeStateStatus": "UNKNOWN"}, "not mergeable: GitHub has not worked it out yet"),
    ({"mergeable": "MERGEABLE", "mergeStateStatus": "UNSTABLE"}, "mergeable (a non-required check failed)"),
])
def test_merge_words(fields, want):
    assert WT.merge_words(pr([], **fields)) == want


# ---- wait-job ----------------------------------------------------------------------------------------------------
def _py(code):
    return [sys.executable, "-c", code]


def _queue_run(code, kind="test"):
    cmd = _py(code)
    j = job("unit tests", cmd=list(cmd), kind=kind)
    rc = Q.run_in_slot(j, cfg(), list(cmd), free_fn=lambda: 64 * GB, plan_fn=dict, out=io.StringIO())
    return j["id"], rc


def test_a_finished_test_job_keeps_its_last_lines_in_the_log(capfd):
    jid, rc = _queue_run("import sys; print('\\x1b[31mFAILED tests/t.py::test_a\\x1b[0m'); "
                         "print('1 failed, 3 passed in 0.10s'); sys.exit(1)")
    capfd.readouterr()
    e = Q.read_log()[-1]
    assert rc == 1 and e["tail"] == ["FAILED tests/t.py::test_a", "1 failed, 3 passed in 0.10s"]


def test_wait_job_answers_a_failed_job_with_its_exit_code_and_failing_lines(capfd):
    jid, _ = _queue_run("import sys; [print('setup line %d' % i) for i in range(30)]; "
                        "print('FAILED tests/t.py::test_b - boom'); print('1 failed, 9 passed in 0.2s'); sys.exit(1)")
    capfd.readouterr()
    a = WT.wait_job(str(jid), 60, Q, say=lambda s: None)
    out = WT.job_text(a)
    assert a["verdict"] == "failed" and a["rc"] == 1
    assert out.splitlines()[0].startswith("queue job #%s unit tests: FAILED (exit 1)" % jid)
    assert "FAILED tests/t.py::test_b - boom" in out
    assert len(a["lines"]) <= WT.MAX_LOG_LINES and "setup line 3" not in out


def test_wait_job_answers_a_passed_job_in_one_short_line(capfd):
    jid, _ = _queue_run("print('5 passed in 0.10s')")
    capfd.readouterr()
    a = WT.wait_job(str(jid), 60, Q, say=lambda s: None)
    out = WT.job_text(a)
    assert a["verdict"] == "ok" and out.splitlines()[0].startswith("queue job #%s unit tests: ok (exit 0)" % jid)
    assert len(out.splitlines()) <= 3


def test_wait_job_waits_while_the_job_runs_reading_only_local_files():
    state = {"v": Q.STATE_V, "seq": 1, "jobs": [{"id": 4, "label": "build", "state": "running"}]}
    entry = {"id": 4, "label": "build", "rc": 0, "outcome": "ok", "asked": 10.0, "started": 10.0, "ended": 130.0}

    class FakeQ:
        looks = 0

        def load(self):
            self.looks += 1
            return state if self.looks < 3 else {"v": Q.STATE_V, "seq": 1, "jobs": []}

        def read_log(self):
            return [entry] if self.looks >= 3 else []

        def snapshot(self):
            return {}

        def rerun_output(self, job_id):
            return "missing"

    clock, said = Clock(), []
    a = WT.wait_job("4", 3600, FakeQ(), clock=clock, sleep=clock.sleep, say=said.append)
    assert a["verdict"] == "ok" and a["minutes"] == 2.0
    assert clock.sleeps == [WT.JOB_POLL_S] * 2 and len(said) == 1        # one line said while waiting, not one a look
    assert "pass its output file with --log" in WT.job_text(a)


def test_wait_job_reads_a_given_output_file_when_the_queue_kept_none(tmp_path):
    log = tmp_path / "job.out"
    log.write_text("compiling\nerror: missing semicolon at 3:14\nbuild failed\n", encoding="utf-8")
    entry = {"id": 5, "label": "build", "rc": 2, "outcome": "failed", "ended": 50.0, "started": 20.0}

    class FakeQ:
        def load(self):
            return {"jobs": []}

        def read_log(self):
            return [entry]

    a = WT.wait_job("5", 60, FakeQ(), log_file=str(log), say=lambda s: None)
    assert "error: missing semicolon at 3:14" in WT.job_text(a) and a["rc"] == 2


def test_wait_job_gives_up_at_its_time_limit():
    class FakeQ:
        def load(self):
            return {"jobs": [{"id": 6, "label": "drive", "state": "waiting"}]}

        def read_log(self):
            return []

        def snapshot(self):
            return {}

    clock = Clock()
    a = WT.wait_job("6", 60, FakeQ(), clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert a["verdict"] == "gave up" and "gave up after" in WT.job_text(a) and "still waiting" in WT.job_text(a)


def test_wait_job_without_an_id_takes_this_sessions_newest_job(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-under-test")

    class FakeQ:
        def load(self):
            return {"jobs": [{"id": 9, "session": "someone-else", "asked": 99.0},
                             {"id": 8, "session": "session-under-test", "asked": 50.0}]}

        def read_log(self):
            return [{"id": 3, "session": "session-under-test", "asked": 10.0}]

    assert WT.newest_job(FakeQ(), "session-under-test") == "8"
    assert WT.newest_job(FakeQ(), "") is None


def test_useful_lines_keep_failures_and_the_end():
    lines = ["noise %d" % i for i in range(30)] + ["Traceback (most recent call last):", "ValueError: bad"] + \
        ["teardown %d" % i for i in range(6)]
    got = WT.useful_lines(lines)
    assert "Traceback (most recent call last):" in got and got[-1] == "teardown 5" and "noise 3" not in got


def test_wait_job_names_a_job_that_left_the_queue_without_running():
    class FakeQ:
        looks = 0

        def load(self):
            self.looks += 1
            return {"jobs": [{"id": 12, "label": "suite", "state": "waiting"}]} if self.looks == 1 else {"jobs": []}

        def read_log(self):
            return []

        def snapshot(self):
            return {}

    clock = Clock()
    a = WT.wait_job("12", 3600, FakeQ(), clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert a["verdict"] == "dropped" and "left the queue without running" in WT.job_text(a)


def test_wait_job_looks_twice_before_calling_a_job_unknown():
    class FakeQ:
        looks = 0

        def load(self):
            self.looks += 1
            return {"jobs": []}

        def read_log(self):
            return [{"id": 13, "label": "late", "rc": 0, "outcome": "ok"}] if self.looks >= 2 else []

    clock = Clock()
    a = WT.wait_job("13", 60, FakeQ(), clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert a["verdict"] == "ok" and clock.sleeps == [1.0]


def test_wait_job_for_an_unknown_id_is_a_read_error_not_a_timeout(capsys, monkeypatch):
    import argparse
    monkeypatch.setattr(WT, "wait_job", lambda *a, **k: {"id": "77", "verdict": "unknown", "note": "no job #77"})
    rc = WT.cmd_wait_job(argparse.Namespace(id="77", log=None, timeout=1, json=False))
    assert rc == WT.EXIT_ERROR


def test_wait_job_names_the_job_that_runs_a_stopped_one_again():
    class FakeQ:
        def load(self):
            return {"jobs": [{"id": 21, "rerun_of": 20, "state": "waiting"}]}

        def read_log(self):
            return [{"id": 20, "label": "suite", "rc": None, "outcome": "released"}]

    a = WT.wait_job("20", 60, FakeQ(), say=lambda s: None)
    assert a["rerun"] == "21" and "it runs again as #21: `gnomonkit wait-job 21`" in WT.job_text(a)
