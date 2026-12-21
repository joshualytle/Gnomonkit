#!/usr/bin/env python3
"""Which of the gates workflow's heavy steps a pull request run needs.

The leak gates (leakcheck, provenance, gitleaks) run on every pull request run and are never decided
here. This script decides only the steps whose result cannot change for the run in hand:

  tests  skipped when the head commit already passed them in an earlier run of this workflow (a title
         or body edit re-runs the gates on the same commit), or when every changed file is prose that
         no test or check reads.
  audit  (pip-audit) skipped unless the pinned CI packages changed; security.yml audits them weekly,
         so an advisory published later is still caught.

Anything it cannot work out (a git or API error, an unexpected event) runs the step: it fails toward
running, never toward skipping. Decisions go to $GITHUB_OUTPUT as `tests=run|skip` and
`audit=run|skip`, with one reason line each in the log.

Usage (in gates.yml): python3 scripts/ci_scope.py BASE_SHA HEAD_SHA
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Directories whose files are code, tests, fixtures or CI: a change under any of them runs the tests,
# whatever the file type (skills are Markdown that tests read).
CODE_DIRS = ("plugins/", "tests/", "scripts/", "bench/", "release/", ".github/", ".claude-plugin/", "assets/")

# Prose that tests only ever write as synthetic fixtures, never read from this repository
# (tests/test_ci_scope.py checks that no test reads it from ROOT).
UNREAD_PROSE = frozenset({"CHANGELOG.md"})

AUDITED = ".github/requirements-ci.txt"
TESTS_STEP = "tests"
SHARD_JOB_PREFIX = "tests (shard"
WORKFLOW_PATH = ".github/workflows/gates.yml"


def test_text(root=ROOT):
    """The text of every Python file under tests/ and bench/, which is where a read of a repo file lives."""
    parts = []
    for top in ("tests", "bench"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, top)):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for name in filenames:
                if name.endswith(".py"):
                    with open(os.path.join(dirpath, name), encoding="utf-8", errors="replace") as fh:
                        parts.append(fh.read())
    return "\n".join(parts)


def prose_only(paths, tests_text):
    """(True, reason) when every changed path is Markdown outside the code directories that no test names."""
    if not paths:
        return False, "no changed files listed"
    for p in paths:
        if not p.endswith(".md") or p.startswith(CODE_DIRS):
            return False, "%s can affect the tests" % p
        if p in UNREAD_PROSE:
            continue
        if os.path.basename(p) in tests_text:
            return False, "%s is named in the tests" % p
    return True, "only prose no test reads changed (%d file%s)" % (len(paths), "" if len(paths) == 1 else "s")


def changed_files(base, head, root=ROOT):
    out = subprocess.run(["git", "diff", "--name-only", "%s...%s" % (base, head)], cwd=root,
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        return None
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def gh_json(path, runner=subprocess.run):
    """A GitHub API read through the gh CLI. A runner without gh (a self-hosted one need not have it) raises
    RuntimeError like a failed call, so the caller runs the step instead of crashing the scope job."""
    try:
        out = runner(["gh", "api", path], capture_output=True, text=True, encoding="utf-8")
    except OSError as exc:
        raise RuntimeError("gh api %s could not start: %s" % (path, exc.__class__.__name__))
    if out.returncode != 0:
        raise RuntimeError("gh api %s failed" % path)
    return json.loads(out.stdout)


def tests_passed_before(repo, head_sha, run_id, runner=subprocess.run):
    """The id of an earlier run of gates.yml on this exact head commit whose tests step succeeded, or None."""
    runs = gh_json("repos/%s/actions/runs?head_sha=%s&event=pull_request&per_page=50" % (repo, head_sha),
                   runner)["workflow_runs"]
    for run in runs:
        if str(run.get("id")) == str(run_id) or run.get("path") != WORKFLOW_PATH or run.get("head_sha") != head_sha:
            continue
        if run.get("status") != "completed":
            continue
        jobs = gh_json("repos/%s/actions/runs/%s/jobs?per_page=100" % (repo, run["id"]), runner)["jobs"]
        if tests_job_passed(jobs):
            return run["id"]
    return None


def tests_job_passed(jobs):
    """True when every test job of a run passed its tests step: all the `tests (shard n)` jobs, or, in a run
    from before the suite was sharded, the one job that has a tests step. A shard that was skipped,
    cancelled or never started has no passed step, so a partly run suite is never taken as passed."""
    shards = [j for j in jobs if (j.get("name") or "").startswith(SHARD_JOB_PREFIX)]
    if shards:
        return all(any(s.get("name") == TESTS_STEP and s.get("conclusion") == "success"
                       for s in j.get("steps") or []) for j in shards)
    return any(s.get("name") == TESTS_STEP and s.get("conclusion") == "success"
               for j in jobs for s in j.get("steps") or [])


def decide(event, paths, tests_text, repo, run_id, runner=subprocess.run):
    """{'tests': (run?, reason), 'audit': (run?, reason)} for one pull_request event."""
    pr = event.get("pull_request") or {}
    head = (pr.get("head") or {}).get("sha", "")
    tests = (True, "tests run")
    if event.get("action") == "edited" and "base" not in (event.get("changes") or {}) and head:
        try:
            earlier = tests_passed_before(repo, head, run_id, runner)
        except (RuntimeError, ValueError, KeyError):
            earlier = None
        if earlier:
            tests = (False, "commit %s already passed the tests in run %s; only the PR text changed" % (head[:12], earlier))
    if tests[0]:
        if paths is None:
            tests = (True, "could not list the changed files")
        else:
            only, why = prose_only(paths, tests_text)
            tests = (not only, why)
    if paths is None:
        audit = (True, "could not list the changed files")
    elif AUDITED in paths:
        audit = (True, "%s changed" % AUDITED)
    else:
        audit = (False, "%s unchanged; security.yml audits it weekly" % AUDITED)
    return {"tests": tests, "audit": audit}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: ci_scope.py BASE_SHA HEAD_SHA", file=sys.stderr)
        return 2
    base, head = argv
    event = {}
    if os.environ.get("GITHUB_EVENT_PATH"):
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            event = json.load(fh)
    result = decide(event, changed_files(base, head, ROOT), test_text(ROOT), os.environ.get("GITHUB_REPOSITORY", ""),
                    os.environ.get("GITHUB_RUN_ID", ""))
    lines = []
    for key in ("tests", "audit"):
        run, why = result[key]
        print("%s: %s (%s)" % (key, "run" if run else "skip", why))
        lines.append("%s=%s" % (key, "run" if run else "skip"))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
