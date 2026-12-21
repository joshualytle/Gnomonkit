"""Where the CI workflows run (.github/workflows/*.yml; docs/LEAK-GATES.md, "Where CI runs").

Every job that can run in the private development repository takes the same runner choice: the
CI_RUNNER_LINUX repository variable (a self-hosted label) when it is set and the pull request is not from a
fork; GitHub-hosted Linux on a public repository or with CI_ALLOW_HOSTED=1; otherwise an empty value, so
the job fails before any runner is assigned and spends no paid minutes. Jobs that run only on the public
repository stay GitHub-hosted, never the variable. These tests fail when a job drifts from that."""
import glob
import os

import pytest

yaml = pytest.importorskip("yaml")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = sorted(glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")))

SELECTOR = ("${{ (!github.event.pull_request.head.repo.fork && vars.CI_RUNNER_LINUX) || "
            "((!github.event.repository.private || vars.CI_ALLOW_HOSTED == '1') && 'ubuntu-24.04') || '' }}")
HOSTED = "ubuntu-24.04"
PUBLIC_ONLY = "github.event.repository.private == false"


def jobs():
    out = []
    for path in WORKFLOWS:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        for name, job in (data.get("jobs") or {}).items():
            out.append((os.path.basename(path), name, job))
    return out


def test_there_are_workflows_to_check():
    assert len(jobs()) >= 5


@pytest.mark.parametrize("wf,name,job", jobs(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_job_takes_the_runner_choice_or_is_public_only(wf, name, job):
    runs_on = job.get("runs-on")
    public_only = PUBLIC_ONLY in str(job.get("if") or "")
    if public_only:
        # Fork pull requests and strangers' posts reach these jobs: never a self-hosted machine.
        assert runs_on == HOSTED, "%s/%s runs only on the public repository and must stay hosted" % (wf, name)
    else:
        assert runs_on == SELECTOR, "%s/%s must use the shared runner choice, not %r" % (wf, name, runs_on)


@pytest.mark.parametrize("wf,name,job", jobs(), ids=lambda v: v if isinstance(v, str) else "")
def test_no_step_assumes_a_hosted_image(wf, name, job):
    """A persistent self-hosted runner has no passwordless sudo and shares its home and /tmp between jobs."""
    for step in job.get("steps") or []:
        script = step.get("run") or ""
        assert "sudo " not in script, "%s/%s: no sudo on a self-hosted runner" % (wf, name)
        assert "pip install" not in script or "--user" not in script, \
            "%s/%s: install into a venv under $RUNNER_TEMP, not the shared home" % (wf, name)



@pytest.mark.parametrize("wf,name,job", jobs(), ids=lambda v: v if isinstance(v, str) else "")
def test_a_step_running_the_tests_puts_its_venv_on_path(wf, name, job):
    """Some tests start `python` by name; a self-hosted Linux runner may have only `python3`, so the step that
    runs pytest from a venv puts that venv first on PATH."""
    for step in job.get("steps") or []:
        script = step.get("run") or ""
        if "-m pytest" in script and "venv" in script:
            assert 'export PATH="$RUNNER_TEMP/venv/bin:$PATH"' in script, \
                "%s/%s: put the venv on PATH before running the tests" % (wf, name)

def evaluate(fork, private, runner_var, allow_hosted):
    """The selector's meaning, written out: what `runs-on` comes to for one case ('' fails the job)."""
    if not fork and runner_var:
        return runner_var
    if not private or allow_hosted == "1":
        return HOSTED
    return ""


@pytest.mark.parametrize("fork,private,var,allow,want", [
    (False, True, "self-hosted-label", "", "self-hosted-label"),   # private, variable set
    (False, True, "", "", ""),                                     # private, no variable: fails, no minutes
    (False, True, "", "1", HOSTED),                                # private, hosted accepted on purpose
    (True, True, "self-hosted-label", "", ""),                     # fork into a private repo: never self-hosted
    (False, False, "", "", HOSTED),                                # public, nothing set: hosted, free
    (True, False, "self-hosted-label", "", HOSTED),                # public fork PR: never self-hosted
])
def test_the_selector_cases(fork, private, var, allow, want):
    assert evaluate(fork, private, var, allow) == want
    # The expression keeps the shape evaluate() reads: variable first and fork-gated, hosted only when
    # public or allowed, then the empty value.
    assert SELECTOR.index("vars.CI_RUNNER_LINUX") < SELECTOR.index("'ubuntu-24.04'") < SELECTOR.rindex("''")
    assert "!github.event.pull_request.head.repo.fork && vars.CI_RUNNER_LINUX" in SELECTOR


def test_pull_request_workflows_cancel_superseded_runs_and_skip_drafts():
    for path in WORKFLOWS:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        on = data.get(True) or data.get("on") or {}
        if "pull_request" not in on:
            continue
        name = os.path.basename(path)
        assert (data.get("concurrency") or {}).get("cancel-in-progress") is True, name
        for job_name, job in data["jobs"].items():
            cond = str(job.get("if") or "")
            pr_never = "github.event_name ==" in cond and "pull_request" not in cond  # schedule/dispatch only
            assert "draft" in cond or pr_never, "%s/%s runs on draft pull requests" % (name, job_name)
