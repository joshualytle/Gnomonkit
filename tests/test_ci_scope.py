"""Tests for scripts/ci_scope.py: which heavy gates steps a pull request run needs. Synthetic data only;
the doc names here are made up, so they never shadow a real doc in the tests-name check."""
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import ci_scope  # noqa: E402

HEAD = "a" * 40
REPO = "someone/sample"


class Done:
    def __init__(self, stdout, returncode=0):
        self.stdout, self.returncode = stdout, returncode


def fake_gh(runs, jobs_by_run, fail=False):
    calls = []

    def run(args, **_):
        calls.append(args)
        if fail:
            return Done("", 1)
        path = args[2]
        if "/jobs" in path:
            rid = path.split("/runs/")[1].split("/")[0]
            return Done(json.dumps({"jobs": jobs_by_run.get(rid, [])}))
        return Done(json.dumps({"workflow_runs": runs}))
    run.calls = calls
    return run


def a_run(rid, path=ci_scope.WORKFLOW_PATH, status="completed", head=HEAD):
    return {"id": rid, "path": path, "status": status, "head_sha": head}


def step_result(conclusion):
    return [{"steps": [{"name": "leakcheck (every tracked file)", "conclusion": "success"},
                       {"name": ci_scope.TESTS_STEP, "conclusion": conclusion}]}]


def event(action="synchronize", changes=None):
    e = {"action": action, "pull_request": {"head": {"sha": HEAD}}}
    if changes is not None:
        e["changes"] = changes
    return e


# ---- prose_only ---------------------------------------------------------------------------------

@pytest.mark.parametrize("paths", [["docs/GUIDE-QX.md"], ["NOTES-QX.md", "docs/specs/plan-qx.md"], ["CHANGELOG.md"]])
def test_prose_no_test_reads_skips_the_tests(paths):
    only, why = ci_scope.prose_only(paths, tests_text="nothing relevant")
    assert only, why


@pytest.mark.parametrize("paths", [
    ["plugins/core/skills/x/SKILL.md"],      # skills are Markdown the tests read
    ["tests/fixture.md"], [".github/notes.md"], ["scripts/README.md"],
    ["docs/GUIDE-QX.md", "plugins/core/hooks/x.py"],
    ["docs/GUIDE-QX.yml"], [],
])
def test_code_or_mixed_changes_run_the_tests(paths):
    assert not ci_scope.prose_only(paths, tests_text="")[0]


def test_prose_a_test_names_runs_the_tests():
    only, why = ci_scope.prose_only(["docs/GUIDE-QX.md"], tests_text='read(os.path.join("docs", "GUIDE-QX.md"))')
    assert not only and "named in the tests" in why


def test_no_test_reads_the_real_changelog():
    # UNREAD_PROSE is only safe while tests write CHANGELOG.md as a synthetic fixture and never open the
    # repository's own copy. A test that does should take it out of UNREAD_PROSE.
    text = ci_scope.test_text()
    for name in ci_scope.UNREAD_PROSE:
        stem = re.escape(name)
        assert not re.search(r"ROOT[^\n]*%s" % stem, text), name
        assert not re.search(r"read\(\s*[\"']%s" % stem, text), name


def test_real_docs_the_tests_read_are_not_prose():
    text = ci_scope.test_text()
    for doc in ("README.md", "DISCLAIMER.md"):
        assert not ci_scope.prose_only([doc], text)[0], doc


# ---- tests_passed_before --------------------------------------------------------------------------

def test_an_earlier_passing_run_on_the_same_commit_is_found():
    gh = fake_gh([a_run(7), a_run(5)], {"7": step_result("failure"), "5": step_result("success")})
    assert ci_scope.tests_passed_before(REPO, HEAD, run_id=9, runner=gh) == 5


@pytest.mark.parametrize("runs,jobs", [
    ([a_run(9)], {"9": step_result("success")}),                                  # the current run itself
    ([a_run(5, path=".github/workflows/other.yml")], {"5": step_result("success")}),
    ([a_run(5, status="in_progress")], {"5": step_result("success")}),
    ([a_run(5, head="b" * 40)], {"5": step_result("success")}),
    ([a_run(5)], {"5": step_result("skipped")}),                                  # skipped is not passed
    ([a_run(5)], {"5": step_result("cancelled")}),
    ([], {}),
])
def test_nothing_else_counts_as_passed(runs, jobs):
    assert ci_scope.tests_passed_before(REPO, HEAD, run_id=9, runner=fake_gh(runs, jobs)) is None


def shard_jobs(*conclusions):
    return [{"name": "tests (shard %d)" % n,
             "steps": [{"name": ci_scope.TESTS_STEP, "conclusion": c}]} for n, c in enumerate(conclusions, 1)]


def test_a_run_whose_every_shard_passed_counts_as_passed():
    jobs = [{"name": "leak gates", "steps": [{"name": "gitleaks", "conclusion": "success"}]}]
    jobs += shard_jobs("success", "success", "success", "success")
    assert ci_scope.tests_passed_before(REPO, HEAD, 9, fake_gh([a_run(5)], {"5": jobs})) == 5


@pytest.mark.parametrize("conclusions", [("success", "failure", "success", "success"),
                                         ("success", "success", "cancelled", "success"),
                                         ("success", "skipped", "success", "success"),
                                         ("success", "success", "success", None)])
def test_a_run_with_a_shard_that_did_not_pass_does_not(conclusions):
    jobs = shard_jobs(*conclusions)
    assert ci_scope.tests_passed_before(REPO, HEAD, 9, fake_gh([a_run(5)], {"5": jobs})) is None


# ---- decide -----------------------------------------------------------------------------------------

def test_a_body_edit_on_a_passed_commit_skips_the_tests():
    gh = fake_gh([a_run(5)], {"5": step_result("success")})
    d = ci_scope.decide(event("edited", {"body": {"from": "x"}}), ["plugins/core/x.py"], "", REPO, 9, gh)
    assert d["tests"][0] is False and "already passed" in d["tests"][1]


def test_a_body_edit_after_a_failed_test_run_runs_them_again():
    gh = fake_gh([a_run(5)], {"5": step_result("failure")})
    d = ci_scope.decide(event("edited", {"body": {"from": "x"}}), ["plugins/core/x.py"], "", REPO, 9, gh)
    assert d["tests"][0] is True


def test_a_base_change_never_reuses_an_earlier_result():
    gh = fake_gh([a_run(5)], {"5": step_result("success")})
    d = ci_scope.decide(event("edited", {"base": {"ref": {"from": "x"}}}), ["plugins/core/x.py"], "", REPO, 9, gh)
    assert d["tests"][0] is True and gh.calls == []


def test_a_push_never_reuses_an_earlier_result():
    gh = fake_gh([a_run(5)], {"5": step_result("success")})
    d = ci_scope.decide(event("synchronize"), ["plugins/core/x.py"], "", REPO, 9, gh)
    assert d["tests"][0] is True and gh.calls == []


def test_an_api_failure_runs_the_tests():
    d = ci_scope.decide(event("edited", {}), ["plugins/core/x.py"], "", REPO, 9, fake_gh([], {}, fail=True))
    assert d["tests"][0] is True


def test_a_runner_without_gh_runs_the_tests():
    """A self-hosted runner need not have the gh CLI: the scope job must not crash, it runs the tests."""
    def no_gh(args, **_):
        raise FileNotFoundError(args[0])
    d = ci_scope.decide(event("edited", {}), ["plugins/core/x.py"], "", REPO, 9, no_gh)
    assert d["tests"][0] is True


def test_unknown_changed_files_run_everything():
    d = ci_scope.decide(event(), None, "", REPO, 9, fake_gh([], {}))
    assert d["tests"][0] is True and d["audit"][0] is True


def test_the_audit_runs_only_when_its_packages_change():
    assert ci_scope.decide(event(), [ci_scope.AUDITED], "", REPO, 9, fake_gh([], {}))["audit"][0] is True
    assert ci_scope.decide(event(), ["plugins/core/x.py"], "", REPO, 9, fake_gh([], {}))["audit"][0] is False


# ---- the script end to end on a throwaway repository ----------------------------------------------

def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_main_writes_both_decisions(tmp_path, monkeypatch):
    repo = tmp_path / "r"
    repo.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=repo)
    sh("git", "config", "user.email", "someone@example.com", cwd=repo)
    sh("git", "config", "user.name", "someone", cwd=repo)
    sh("git", "config", "commit.gpgsign", "false", cwd=repo)
    (repo / "a.py").write_text("x = 1\n")
    sh("git", "add", ".", cwd=repo)
    sh("git", "commit", "-q", "-m", "base", cwd=repo)
    base = sh("git", "rev-parse", "HEAD", cwd=repo)
    (repo / "GUIDE-QX.md").write_text("words\n")
    sh("git", "add", ".", cwd=repo)
    sh("git", "commit", "-q", "-m", "docs", cwd=repo)
    head = sh("git", "rev-parse", "HEAD", cwd=repo)
    out = tmp_path / "out.txt"
    ev = tmp_path / "event.json"
    ev.write_text(json.dumps(event()))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(ev))
    monkeypatch.setattr(ci_scope, "ROOT", str(repo))
    assert ci_scope.main([base, head]) == 0
    assert out.read_text().split() == ["tests=skip", "audit=skip"]


def test_main_needs_two_shas():
    assert ci_scope.main([]) == 2
