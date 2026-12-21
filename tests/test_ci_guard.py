"""The CI-runner guard (plugins/core/hooks/ci_guard.py): no bypass, the user's approvals, old justifications.

Synthetic data only: made-up repositories, a made-up Gnomonkit home and personal profile under a temp dir.
Hook payloads are Python objects, never shell text.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "plugins" / "core" / "hooks"
GUARD = HOOKS / "ci_guard.py"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
sys.path.insert(0, str(HOOKS))
import gk_blocks as B  # noqa: E402
from timing_bounds import bound  # noqa: E402

JOB = "name: checks\non: [pull_request]\njobs:\n  test:\n    runs-on: self-hosted\n    steps:\n      - run: make test\n"
NO_JOB = "name: checks\non: [pull_request]\njobs: {}\n"


@pytest.fixture
def env(tmp_path):
    """A home with an allow list naming one project, an allowed repo, a refused repo and a worktree of each."""
    home = tmp_path / "home"
    gk = home / ".gnomonkit"
    gk.mkdir(parents=True)
    projects = tmp_path / "projects"
    allowed, other = projects / "alpha-app", projects / "beta-tool"
    for repo in (allowed, other):
        (repo / ".git" / "worktrees").mkdir(parents=True)
        (repo / ".github" / "workflows").mkdir(parents=True)
    wt = projects / "beta-tool.worktrees" / "fix-1"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: %s\n" % (other / ".git" / "worktrees" / "fix-1"), encoding="utf-8")
    awt = projects / "alpha-app.worktrees" / "feat-2"
    awt.mkdir(parents=True)
    (awt / ".git").write_text("gitdir: %s\n" % (allowed / ".git" / "worktrees" / "feat-2"), encoding="utf-8")
    profile = home / "personal.toml"
    profile.write_text('[delivery]\nci_runner_projects = ["alpha-app"]\n', encoding="utf-8")
    return {"home": home, "gk": gk, "allowed": allowed, "other": other, "wt": wt, "awt": awt, "profile": profile}


def child_env(e, **more):
    out = {k: v for k, v in os.environ.items() if not k.startswith("GNOMONKIT_") and not k.startswith("CLAUDE")}
    out.update(HOME=str(e["home"]), USERPROFILE=str(e["home"]), GNOMONKIT_HOME=str(e["gk"]),
               GNOMONKIT_PERSONAL_PROFILE=str(e["profile"]))
    out.update(more)
    return out


def run(e, payload, script=GUARD, **more):
    payload.setdefault("session_id", "sess-synthetic-0001")
    r = subprocess.run([sys.executable, str(script)], input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", env=child_env(e, **more), creationflags=NOWIN)
    return r.returncode, r.stderr


def write(path, content, cwd):
    return {"tool_name": "Write", "cwd": str(cwd), "tool_input": {"file_path": str(path), "content": content}}


def shell(cmd, cwd):
    return {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": cmd}}


def jlog(e):
    p = e["gk"] / B.JUSTIFICATION_NAME
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


# ---- the allow list ----------------------------------------------------------------------------------
def test_off_when_no_allow_list(env):
    env["profile"].write_text("[delivery]\n", encoding="utf-8")
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, JOB, env["other"]))[0] == 0
    assert run(env, shell("gh workflow run ci.yml", env["other"]))[0] == 0


def test_refused_outside_the_list_and_explains(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    code, err = run(env, write(wf, JOB, env["other"]))
    assert code == 2
    assert "beta-tool" in err and "BLOCKED: no." in err and "locally" in err
    assert "ci request --project" in err and "--reason" in err and "ci-justification" not in err.split("(This")[0]
    assert "Gnomonkit's CI-runner guard, not Claude Code" in err


def test_allowed_by_name_by_path_and_in_a_worktree(env):
    wf = env["allowed"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, JOB, env["allowed"]))[0] == 0
    env["profile"].write_text('[delivery]\nci_runner_projects = [%s]\n' % json.dumps(str(env["allowed"])),
                              encoding="utf-8")
    assert run(env, write(wf, JOB, env["allowed"]))[0] == 0
    awf = env["awt"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(awf, JOB, env["awt"]))[0] == 0


def test_a_worktree_counts_as_its_project(env):
    wf = env["wt"] / ".github" / "workflows" / "ci.yml"
    code, err = run(env, write(wf, JOB, env["wt"]))
    assert code == 2 and "beta-tool" in err


# ---- the working folder in a POSIX shell's drive form (#705) ---------------------------------------------
def shell_forms(folder):
    """The folder as Git Bash, Cygwin and WSL report it, plus Windows variants: lower-case drive, back
    slashes, a trailing slash. Built from the temp folder at runtime."""
    win = str(folder)
    fwd = win.replace("\\", "/")
    drive, rest = fwd[0], fwd[2:]
    return {"msys": "/" + drive.lower() + rest, "msys-upper": "/" + drive.upper() + rest + "/",
            "cygwin": "/cygdrive/" + drive.lower() + rest, "wsl": "/mnt/" + drive.lower() + rest,
            "forward": drive.lower() + ":" + rest + "/", "back": win + "\\"}


RERUN = "gh api -X POST repos/demo-owner/demo-repo/actions/runs/123/rerun-failed-jobs"


@pytest.mark.skipif(os.name != "nt", reason="POSIX drive forms name Windows folders only on Windows")
@pytest.mark.parametrize("form", ["msys", "msys-upper", "cygwin", "wsl", "forward", "back"])
@pytest.mark.parametrize("by", ["name", "path", "msys-path"])
def test_an_allowed_project_passes_from_every_path_form(env, form, by):
    entry = {"name": "alpha-app", "path": str(env["allowed"]), "msys-path": shell_forms(env["allowed"])["msys"]}[by]
    env["profile"].write_text('[delivery]\nci_runner_projects = [%s]\n' % json.dumps(entry), encoding="utf-8")
    cwd = shell_forms(env["allowed"])[form]
    code, err = run(env, shell(RERUN, cwd))
    assert code == 0, err
    awt = shell_forms(env["awt"])[form]
    assert run(env, shell(RERUN, awt))[0] == 0               # its worktree, as before
    wf = shell_forms(env["allowed"])[form].rstrip("/\\") + "/.github/workflows/ci.yml"
    assert run(env, write(wf, JOB, cwd))[0] == 0
    assert run(env, shell("cd %s && gh run rerun 9" % shell_forms(env["allowed"])[form], env["other"]))[0] == 0


@pytest.mark.skipif(os.name != "nt", reason="POSIX drive forms name Windows folders only on Windows")
@pytest.mark.parametrize("form", ["msys", "msys-upper", "cygwin", "wsl", "forward", "back"])
def test_a_project_off_the_list_is_refused_from_every_path_form_and_named_the_windows_way(env, form):
    env["profile"].write_text('[delivery]\nci_runner_projects = [%s]\n' % json.dumps(str(env["allowed"])),
                              encoding="utf-8")
    code, err = run(env, shell(RERUN, shell_forms(env["other"])[form]))
    assert code == 2 and "beta-tool" in err
    assert '--project "%s"' % env["other"] in err             # the real Windows folder, drive not doubled
    code, err = run(env, shell(RERUN, shell_forms(env["wt"])[form]))
    assert code == 2 and '--project "%s"' % env["other"] in err   # a worktree still counts as its project


def test_posix_paths_stay_posix_off_windows():
    sys.path.insert(0, str(HOOKS))
    import gk_grants as GR
    assert GR.from_msys("/mnt/c/demo-repo", windows=False) == "/mnt/c/demo-repo"
    assert GR.from_msys("/c/demo-repo", windows=False) == "/c/demo-repo"


def test_plugin_option_wins_over_the_profile(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, JOB, env["other"]), CLAUDE_PLUGIN_OPTION_CI_RUNNER_PROJECTS="beta-tool;x")[0] == 0


def test_comma_separated_text_in_the_profile(env):
    env["profile"].write_text('[delivery]\nci_runner_projects = "alpha-app, beta-tool"\n', encoding="utf-8")
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, JOB, env["other"]))[0] == 0


# ---- workflow files ------------------------------------------------------------------------------------
def test_files_without_a_job_and_other_files_pass(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, NO_JOB, env["other"]))[0] == 0
    assert run(env, write(env["other"] / "notes.yml", JOB, env["other"]))[0] == 0
    assert run(env, write(env["other"] / ".github" / "dependabot.yml", JOB, env["other"]))[0] == 0


def test_other_ci_configs_count_when_not_empty(env):
    assert run(env, write(env["other"] / ".gitlab-ci.yml", "test:\n  script: make\n", env["other"]))[0] == 2
    assert run(env, write(env["other"] / ".gitlab-ci.yml", "\n", env["other"]))[0] == 0


def test_edit_that_keeps_or_removes_the_job(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(JOB, encoding="utf-8")
    keep = {"tool_name": "Edit", "cwd": str(env["other"]),
            "tool_input": {"file_path": str(wf), "old_string": "make test", "new_string": "make check"}}
    assert run(env, keep)[0] == 2                        # any edit that keeps a job, self-hosted or not
    hosted = {"tool_name": "Edit", "cwd": str(env["other"]),
              "tool_input": {"file_path": str(wf), "old_string": "self-hosted", "new_string": "ubuntu-24.04"}}
    assert run(env, hosted)[0] == 2
    drop = {"tool_name": "Edit", "cwd": str(env["other"]),
            "tool_input": {"file_path": str(wf), "old_string": JOB, "new_string": NO_JOB}}
    assert run(env, drop)[0] == 0
    multi = {"tool_name": "MultiEdit", "cwd": str(env["other"]),
             "tool_input": {"file_path": str(wf), "edits": [
                 {"old_string": "make test", "new_string": "make check"},
                 {"old_string": "    runs-on: self-hosted\n", "new_string": ""}]}}
    # a job left without `runs-on` is still a job (a `uses:` job has none and runs a reusable workflow elsewhere)
    assert run(env, multi)[0] == 2
    uses = JOB.replace("    runs-on: self-hosted\n    steps:\n      - run: make test\n",
                       "    uses: o/n/.github/workflows/x.yml@main\n")
    assert run(env, write(wf, uses, env["other"]))[0] == 2


# ---- a workflow edit that keeps a job stays refused: no self-hosted allowance (#943 waits on a design) -----
EXPR = "${{ vars.CI_RUNNER_LINUX || 'ubuntu-24.04' }}"
WHY = "# Why this runs on CI: a synthetic reason no local check can stand in for.\n"


def wf_text(jobs, why=False, on="[pull_request]", extra=""):
    body = "".join("  %s:\n    runs-on: %s\n%s    steps:\n      - run: make %s\n" % (n, r, extra, n) for n, r in jobs)
    return (WHY if why else "") + "name: checks\non: %s\njobs:\n" % on + body


def edit(path, old, new, cwd):
    return {"tool_name": "Edit", "cwd": str(cwd),
            "tool_input": {"file_path": str(path), "old_string": old, "new_string": new}}


def test_self_hosted_only_edits_of_an_existing_workflow_are_refused_as_before(env):
    """The time-out fix allows nothing the guard refused before it: every edit a self-hosted allowance would let
    through, and the shapes its reviews found, is refused with the workflow rule."""
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    base = wf_text([("lint", "[self-hosted, linux]"), ("test", "self-hosted")])
    step = ("      - run: make lint\n", "      - run: make clean\n      - name: lint\n        run: |\n"
            "          make lint-all\n          echo 'done: *.txt && more'\n")
    cases = [
        edit(wf, *step, env["other"]),
        edit(wf, "    runs-on: self-hosted\n", "    runs-on:\n      - self-hosted\n      - linux\n", env["other"]),
        edit(wf, "    runs-on: self-hosted\n", "    runs-on:\n      labels: [self-hosted, linux]\n", env["other"]),
        edit(wf, "name: checks\n", "name: checks\npermissions:\n  contents: read\n", env["other"]),
        write(wf, base.replace("make test", "make check"), env["other"]),
        # a different self-hosted label set
        edit(wf, "[self-hosted, linux]", "[self-hosted, other]", env["other"]),
        # an old_string the file does not hold, and a MultiEdit whose first edit misses
        edit(wf, "echo \u201chi\u201d", "echo hi\n  u:\n    runs-on: ubuntu-latest\n    steps: []", env["other"]),
        {"tool_name": "MultiEdit", "cwd": str(env["other"]), "tool_input": {"file_path": str(wf), "edits": [
            {"old_string": "not in the file", "new_string": "x"}, {"old_string": "make test", "new_string": "y"}]}},
        # a job-level concurrency
        edit(wf, "    runs-on: self-hosted\n", "    runs-on: self-hosted\n    concurrency: {group: g}\n", env["other"]),
    ]
    for payload in cases:
        wf.write_text(base, encoding="utf-8")
        code, err = run(env, payload)
        assert code == 2 and "may not use CI runners" in err, payload["tool_input"]
    # from a worktree of the project too
    wt = env["wt"] / ".github" / "workflows"
    wt.mkdir(parents=True)
    (wt / "ci.yml").write_text(wf_text([("test", "self-hosted")]), encoding="utf-8")
    assert run(env, edit(wt / "ci.yml", "make test", "make check", env["wt"]))[0] == 2
    import ci_guard as G
    assert not hasattr(G, "self_hosted_edit")


@pytest.mark.parametrize("runner", ["ubuntu-24.04", "[self-hosted, ubuntu-latest]", EXPR, "${{ matrix.os }}",
                                    "\n      group: shared-pool"])
def test_a_job_moved_off_self_hosted_is_refused(env, runner):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf_text([("test", "self-hosted")], why=True), encoding="utf-8")
    code, err = run(env, edit(wf, "runs-on: self-hosted", "runs-on: " + runner, env["other"]))
    assert code == 2 and "may not use CI runners" in err


def test_a_new_job_a_removed_job_or_a_new_workflow_is_still_refused(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, JOB, env["other"]))[0] == 2                      # new file, even self-hosted
    wf.write_text(wf_text([("test", "self-hosted"), ("lint", "self-hosted")]), encoding="utf-8")
    three = wf_text([("test", "self-hosted"), ("lint", "self-hosted"), ("extra", "self-hosted")])
    assert run(env, write(wf, three, env["other"]))[0] == 2                    # a job the file did not have
    assert run(env, write(wf, wf_text([("test", "self-hosted")]), env["other"]))[0] == 2   # the set of jobs changed
    reusable = wf_text([("test", "self-hosted"), ("lint", "self-hosted")]).replace(
        "    runs-on: self-hosted\n    steps:\n      - run: make lint\n", "    uses: o/n/.github/workflows/x.yml@main\n")
    assert run(env, write(wf, reusable, env["other"]))[0] == 2


def test_a_kept_hosted_or_expression_runner_is_refused_even_with_a_reason_on_file(env):
    """Review finding 1: keeping a hosted runner's `runs-on` text said nothing about how many runs it starts."""
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    for runner in (EXPR, "ubuntu-24.04"):
        wf.write_text(wf_text([("scan", runner)], why=True), encoding="utf-8")
        assert run(env, edit(wf, "make scan\n", "make clean\n      - run: make scan\n", env["other"]))[0] == 2
        assert run(env, edit(wf, "    steps:", "    timeout-minutes: 360\n    steps:", env["other"]))[0] == 2


MATRIX = "    strategy:\n      matrix:\n        os: [%s]\n"


@pytest.mark.parametrize("before,after", [
    # finding 1: a matrix grown to more operating systems behind a kept `${{ matrix.os }}`
    (wf_text([("t", "${{ matrix.os }}")], why=True, extra=MATRIX % "ubuntu-latest"),
     wf_text([("t", "${{ matrix.os }}")], why=True, extra=MATRIX % "ubuntu-latest, macos-latest, windows-latest")),
    # finding 1: a self-hosted job whose matrix grows runs more often
    (wf_text([("t", "self-hosted")], extra=MATRIX % "a"), wf_text([("t", "self-hosted")], extra=MATRIX % "a, b, c")),
    # finding 1: `on:` changed to a frequent schedule, on a kept hosted and on a self-hosted runner
    (wf_text([("t", "ubuntu-latest")], why=True),
     wf_text([("t", "ubuntu-latest")], why=True, on="\n  schedule:\n    - cron: '* * * * *'")),
    (wf_text([("t", "self-hosted")]), wf_text([("t", "self-hosted")], on="\n  schedule:\n    - cron: '* * * * *'")),
    (wf_text([("t", "self-hosted")]), wf_text([("t", "self-hosted")], on="[pull_request_target]")),
    # top-level concurrency and unknown keys must stay as they were
    (wf_text([("t", "self-hosted")]), "concurrency: {group: x, cancel-in-progress: false}\n"
     + wf_text([("t", "self-hosted")])),
    # finding 1: an alias `runs-on` whose anchor is retargeted to a hosted runner
    (WHY + "x-r: &r self-hosted\n" + wf_text([("t", "*r")]), WHY + "x-r: &r ubuntu-latest\n" + wf_text([("t", "*r")])),
    # finding 2: `runs-on` continued on the lines below its key
    (wf_text([("t", "self-hosted")]), wf_text([("t", "[self-hosted,\n      ubuntu-latest]")])),
    (wf_text([("t", "self-hosted")]), wf_text([("t", "{labels: self-hosted,\n      group: ${{ vars.G }}}")])),
    (wf_text([("t", "self-hosted")]), wf_text([("t", "self-hosted\n      ${{ vars.X }}")])),
    # finding 3: `self-hosted` inside another label or a group name
    (wf_text([("t", "self-hosted")]), wf_text([("t", "my-self-hosted-big")])),
    (wf_text([("t", "self-hosted")]), wf_text([("t", "\n      group: self-hosted-pool")])),
    (wf_text([("t", "self-hosted")]), wf_text([("t", "\n      group: g\n      labels: [self-hosted]")])),
    # a second YAML document after the first
    (wf_text([("t", "self-hosted")]), wf_text([("t", "self-hosted")]) + "---\njobs:\n  z:\n    runs-on: ubuntu-latest\n"),
    # two spellings of runs-on in one job
    (wf_text([("t", "self-hosted")]), wf_text([("t", "self-hosted")]).replace(
        "    steps:", '    "runs-on": ubuntu-latest\n    steps:')),
], ids=["matrix-os-grown", "self-hosted-matrix-grown", "hosted-on-schedule", "self-hosted-on-schedule",
        "pull-request-target", "concurrency-added", "alias-retargeted", "flow-list-continued",
        "flow-map-continued", "plain-continued", "label-substring", "group-substring", "group-with-labels",
        "second-document", "duplicate-runs-on"])
def test_the_review_bypasses_are_refused(env, before, after):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(before, encoding="utf-8")
    code, err = run(env, write(wf, after, env["other"]))
    assert code == 2 and "may not use CI runners" in err


def test_an_unreadable_workflow_counts_as_new(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    anchored = wf_text([("test", "self-hosted")]).replace("  test:\n", "  test: &base\n")
    wf.write_text(anchored, encoding="utf-8")
    assert run(env, edit(wf, "make test", "make check", env["other"]))[0] == 2
    tabbed = wf_text([("test", "self-hosted")]).replace("    steps:", "\tsteps:")
    wf.write_text(tabbed, encoding="utf-8")
    assert run(env, edit(wf, "make test", "make check", env["other"]))[0] == 2
    assert run(env, write(env["other"] / ".gitlab-ci.yml", "test:\n  script: make\n", env["other"]))[0] == 2


# ---- workflow reader: slow lines and other forges (earlier reviews of this fix) ------------------------
def test_a_slow_line_cannot_run_the_reader_past_its_limit():
    """A list item of one word, many spaces and another word made a key pattern backtrack for seconds; the
    reader's line cap refuses it at once (as a job), and a long but ordinary line is read in linear time."""
    import time
    import ci_guard as G
    empty = "name: x\non: [push]\njobs: {}\nx:\n  - a%sz\n"
    t0 = time.monotonic()
    assert G.has_job("gh", empty % (" " * 60000)) is True
    assert time.monotonic() - t0 < bound(1.5)
    t0 = time.monotonic()
    assert G.has_job("gh", empty % (" " * 4000)) is False
    assert time.monotonic() - t0 < bound(1.5)
    assert G.has_job("gh", "name: x\njobs: {}\n" + "# x\n" * (G.MAX_LINES + 1)) is True


def test_the_reader_stops_at_its_deadline():
    import time
    import ci_guard as G
    text = "name: x\non: [push]\njobs: {}\n"
    for _ in range(50):                                                        # a coarse clock may not move
        with pytest.raises(G._Unreadable):
            G._Yaml(text, time.monotonic() - 1).document()
    assert G._Yaml(text, time.monotonic() + 3).document()["jobs"] == {}


HOSTED_TAIL = "  h:\n    runs-on: ubuntu-latest\n    steps: []\n"


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c"])
def test_a_line_break_only_some_readers_honour_is_refused(env, sep):
    """Must-fix 2: to this reader the hosted job below is one comment line; to a YAML 1.1 reader it is a job."""
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    before = wf_text([("t", "self-hosted")])
    wf.write_text(before, encoding="utf-8")
    hidden = before + "# x" + sep + HOSTED_TAIL.replace("\n", sep).rstrip(sep) + "\n"
    assert run(env, write(wf, hidden, env["other"]))[0] == 2
    assert run(env, write(wf, "\ufeff" + before.replace("make t", "make u"), env["other"]))[0] == 2   # a BOM


@pytest.mark.parametrize("jobs", ['  t:\n    "runs-on": ubuntu-latest\n    steps: []\n',
                                  "  t: {runs-on: ubuntu-latest, steps: []}\n",
                                  '  t:\n    "runs\\x2don": ubuntu-latest\n    steps: []\n',
                                  "  t: &a\n    x: 1\n"])
def test_a_new_workflow_whose_job_the_line_pattern_misses_is_refused(env, jobs):
    """Nice-to-have 3: a quoted, flow-style or escaped `runs-on`, or text the reader cannot read, is a job."""
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    assert run(env, write(wf, "name: c\non: [push]\njobs:\n" + jobs, env["other"]))[0] == 2


@pytest.mark.parametrize("tail", ["sub/../ci.yml", "./ci.yml", "/ci.yml", "ci.yml.", "ci.yml ", "ci.yml::$DATA"])
def test_every_spelling_of_a_workflow_path_is_judged(env, tail):
    """Nice-to-have 4: `.`, `..`, doubled slashes and what Windows drops from a name hid the workflow."""
    path = str(env["other"] / ".github" / "workflows") + "/" + tail
    assert run(env, write(path, wf_text([("h", "ubuntu-latest")]), env["other"]))[0] == 2


def test_a_linked_folder_is_judged_by_where_it_points(env, tmp_path):
    link = env["other"] / "link"
    try:
        os.symlink(env["other"] / ".github" / "workflows", link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert run(env, write(link / "ci.yml", wf_text([("h", "ubuntu-latest")]), env["other"]))[0] == 2


def test_a_step_that_starts_other_runs_is_refused(env):
    """Nice-to-have 6: a self-hosted step could start a hosted workflow already in the repository."""
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    before = wf_text([("t", "self-hosted")])
    wf.write_text(before, encoding="utf-8")
    w = "work" + "flow"
    for step in ("gh %s run other.yml" % w, "gh api repos/o/n/actions/%ss/x.yml/dis" % w + "patches",
                 "gh run re" + "run 1", "./con" + "fig.sh --url https://example.invalid/o/n",
                 "uses: some/%s-dis" % w + "patch@v1"):
        line = ("      - " + step + "\n") if step.startswith("uses:") else ("      - run: " + step + "\n")
        assert run(env, edit(wf, "      - run: make t\n", "      - run: make t\n" + line, env["other"]))[0] == 2
    kept = before + "      - run: echo re" + "run notes\n"
    wf.write_text(kept, encoding="utf-8")
    assert run(env, edit(wf, "make t\n", "make u\n", env["other"]))[0] == 2       # as before: a kept job


def test_a_relative_path_reads_the_same_file_for_before_and_after(env):
    """Nice-to-have 7: the edit was applied to the path as given, not the file in the session's folder."""
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf_text([("t", "self-hosted")]), encoding="utf-8")
    rel = ".github/workflows/ci.yml"
    assert run(env, edit(rel, "runs-on: self-hosted", "runs-on: ubuntu-latest", env["other"]))[0] == 2
    assert run(env, edit(rel, "make t\n", "make u\n", env["other"]))[0] == 2


def test_a_gitea_or_forgejo_self_hosted_job_is_refused(env):
    """Nice-to-have 8: on Gitea and Forgejo `self-hosted` is a label any runner may carry."""
    for forge in (".gitea", ".forgejo"):
        wf = env["other"] / forge / "workflows" / "ci.yml"
        wf.parent.mkdir(parents=True)
        wf.write_text(wf_text([("t", "self-hosted")]), encoding="utf-8")
        assert run(env, edit(wf, "make t\n", "make u\n", env["other"]))[0] == 2


# ---- workflow reader: escaped or re-cased keys (earlier reviews of this fix) ---------------------------
@pytest.mark.parametrize("key", ['"str\\x61tegy"', '"str\\u0061tegy"', '"\\x73trategy"', "Strategy",
                                 "STRATEGY", '"Runs-On"', "{'str\\x61tegy': 1}"])
def test_an_escaped_or_differently_cased_job_key_is_refused(env, key):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    before = wf_text([("t", "self-hosted")])
    wf.write_text(before, encoding="utf-8")
    if key.startswith("{"):
        after = before.replace("    steps:", "    with: %s\n    steps:" % key)
    else:
        after = before.replace("    steps:", "    %s: {matrix: {n: [1, 2, 3]}}\n    steps:" % key)
    assert run(env, write(wf, after, env["other"]))[0] == 2


def test_an_escaped_runner_label_is_refused(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf_text([("t", "self-hosted")]), encoding="utf-8")
    for runner in ('[self-hosted, "ubuntu\\x2dlatest"]', "[self-hosted, linux, x64]"):
        assert run(env, write(wf, wf_text([("t", runner)]), env["other"]))[0] == 2


PADDED = 200 * 1024


@pytest.mark.parametrize("pad", ["\n", "  \n", "\t\n"])
def test_a_padded_workflow_is_refused_well_inside_a_second(pad):
    """Must-fix 2: `^\\s*runs-on` ran across blank lines in quadratic time, ahead of every size cap; past the
    hook's time limit the hook is cut off and the write goes through every guard."""
    import time
    import ci_guard as G
    text = pad * (PADDED // len(pad)) + wf_text([("h", "ubuntu-latest")])
    t0 = time.monotonic()
    assert G.has_job("gh", text) is True
    assert time.monotonic() - t0 < bound(1.0)
    # without a job line the reader decides: over its line cap the padding counts as a job, under it no job
    t0 = time.monotonic()
    empty = "name: x\non: [push]\njobs: {}\n"
    assert G.has_job("gh", pad * (PADDED // len(pad)) + empty) is True
    assert G.has_job("gh", pad * (G.MAX_LINES - 10) + empty) is False
    assert time.monotonic() - t0 < bound(1.0)
    assert G.has_job("gh", "\n" * (G.MAX_WORKFLOW + 1)) is True                   # over the cap: a job


def test_a_padded_workflow_write_is_refused_by_the_hook(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    code, err = run(env, write(wf, "\n" * PADDED + wf_text([("h", "ubuntu-latest")]), env["other"]))
    assert code == 2 and "may not use CI runners" in err


@pytest.mark.parametrize("pad", ["\n", " \n", "\n\t"])
def test_a_padded_shell_command_is_decided_well_inside_a_second(pad):
    """The same shape in the shell patterns: `[;&|(\\n{]\\s*` and `\\n\\s*` ran across blank lines."""
    import time
    import ci_guard as G
    padding = pad * (PADDED // len(pad))
    w = "work" + "flow"
    for cmd, want in ((padding + "gh %s run ci.yml" % w, "trigger"), (padding + "echo done", ""),
                      ("cd sub" + padding + "x", "")):
        t0 = time.monotonic()
        assert G.shell_rule(cmd) == want
        G.CD.search(cmd)
        G._writes(cmd)
        G.USES_JOB.search(cmd)
        assert time.monotonic() - t0 < bound(1.0), repr(cmd[-20:])


# ---- time-out fix review 4: a pattern word repeated many times in one shell command ----------------------
# Each shape repeats the start of a shell pattern (`gh `, `> `, `tee `, `(`, `a=(` ...) with nothing after it
# to complete the pattern; a pattern that tried every repeat to the end of the command took seconds per 30 KB.
REPEATS = ["gh ", "gh.exe ", "(gh ", "gh api ", "git ", "> ", ">>", "tee ", "sed ", "sed -i ", "Set-Content ",
           "docker ", "Start-VM ", "VBoxManage startvm ", "variable set ", "(", "{", "$(", "(a=", "=$(", "cd a\n",
           "\n", "  \n"]


def _hook_rc(monkeypatch, e, payload):
    """The guard's entry point, main(), as the hook runs it, in this process: (exit code, seconds)."""
    import io
    import time
    import ci_guard as G
    for k in [k for k in os.environ if k.startswith("GNOMONKIT_") or k.startswith("CLAUDE_PLUGIN_OPTION")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("GNOMONKIT_HOME", str(e["gk"]))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(e["profile"]))
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_CI_RUNNER_PROJECTS", "alpha-app")
    payload.setdefault("session_id", "sess-synthetic-0001")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    t0 = time.monotonic()
    rc = G.main()
    return rc, time.monotonic() - t0


@pytest.mark.parametrize("unit", REPEATS)
def test_a_repeated_pattern_word_cannot_run_a_shell_check_past_its_limit(unit):
    """Must-fix 1 of review 4: `\\bgh\\b[^|;&\\n]*\\bworkflow run` and its kind started again at every `gh` of one
    command and read to its end each time; 100 KB of `gh ` outlasted the hook, which then let the call run."""
    import time
    import ci_guard as G
    w = "work" + "flow"
    pad = (unit * (G.MAX_COMMAND // len(unit) + 1))[:G.MAX_COMMAND - 40]
    for cmd, want in ((pad + "\ngh %s run ci.yml" % w, "trigger"), (pad + " echo done", None)):
        t0 = time.monotonic()
        got = G.shell_rule(cmd)
        G._writes(cmd)
        G._raw_spend(cmd)
        assert time.monotonic() - t0 < bound(1.0), repr(unit)
        if want:
            assert got == want


def test_the_one_command_search_finds_what_the_pattern_finds():
    """The linear search reads the same commands as the plain pattern: a later start in the same command, a
    start whose own blank runs over a line break, a second command and the gh forms of the raw reading."""
    import ci_guard as G
    w = "work" + "flow"
    for cmd, rule in (("gh x gh %s run a" % w, "trigger"), ("gh api x gh\napi actions/runs/1/rerun", "trigger"),
                      ("gh api x; gh api repos/o/r/actions/runs/1/rerun", "trigger"), ("gh x\n%s run" % w, ""),
                      ("echo > a > .github/workflows/x.yml", "shell-write"), ("sed\n-i s/a/b/ .github/workflows/x",
                                                                                "shell-write"),
                      ("docker ps; docker run my-runner", "runner"), ("docker runner; run", "")):
        assert G.shell_rule(cmd) == rule, cmd
        assert bool(rule) == any(rx.search(G.without_text_values(cmd)) for _, rx in G.SHELL_RULES), cmd
    for cmd, got in (("git a git\nb push", "push"), ("git log; git push", "push"), ("gh.exe x gh pr create", "push"),
                     ("gh x %s run" % w, "trigger"), ("git log\npush", "push"), ("git log", "")):
        assert G._raw_spend(cmd) == got, cmd


@pytest.mark.parametrize("unit", REPEATS + ["runs-on ", "- a ", "#x\n"])
def test_the_hook_decides_a_huge_call_well_inside_a_second(env, monkeypatch, unit):
    """The entry point on 100 KB, 500 KB, one past the cap and 5 MB: a shell command past MAX_COMMAND and a
    workflow past MAX_WORKFLOW are refused at once in a project off the list; a big file outside the CI folder
    is neither refused nor slow."""
    import ci_guard as G
    w = "work" + "flow"
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    hosted = wf_text([("h", "ubuntu-latest")])
    for size in (100 * 1024, 500 * 1024, G.MAX_COMMAND + 1, G.MAX_WORKFLOW + 1, 5 * 1024 * 1024):
        pad = (unit * (size // len(unit) + 1))[:size]
        rc, sec = _hook_rc(monkeypatch, env, shell(pad + "\ngh %s run ci.yml" % w, env["other"]))
        assert rc == 2 and sec < bound(1.0), (unit, size, sec)
        rc, sec = _hook_rc(monkeypatch, env, write(wf, pad + hosted, env["other"]))
        assert rc == 2 and sec < bound(1.0), (unit, size, sec)
        rc, sec = _hook_rc(monkeypatch, env, write(env["other"] / "notes.txt", pad, env["other"]))
        assert rc == 0 and sec < bound(1.0), (unit, size, sec)
    # just inside the cap the command is read in full, still well inside a second
    pad = (unit * (G.MAX_COMMAND // len(unit) + 1))[:G.MAX_COMMAND - 40]
    rc, sec = _hook_rc(monkeypatch, env, shell(pad + "\ngh %s run ci.yml" % w, env["other"]))
    assert rc == 2 and sec < bound(1.0), (unit, sec)


def test_a_command_past_the_cap_is_refused_only_while_a_check_is_on(env, monkeypatch):
    import ci_guard as G
    big = "echo " + "a" * G.MAX_COMMAND
    rc, _ = _hook_rc(monkeypatch, env, shell(big, env["other"]))
    assert rc == 2 and "too long" in sys.stderr.getvalue()
    rc, _ = _hook_rc(monkeypatch, env, shell(big, env["allowed"]))
    assert rc == 2                                  # the project is not read past the cap either
    env["profile"].write_text("", encoding="utf-8")
    monkeypatch.setattr(G, "allow_list", lambda: [])
    rc, _ = _hook_rc(monkeypatch, env, shell(big, env["other"]))
    assert rc == 0                                  # no allow list, no share: the guard is off
    rc, _ = _hook_rc(monkeypatch, env, shell(big + " hosted_ci_shares", env["other"]))
    assert rc == 2                                  # naming a protected setting


def test_a_file_of_exactly_the_line_cap_is_read():
    """The empty piece after the final line break was counted as a line."""
    import ci_guard as G
    empty = "name: x\non: [push]\njobs: {}\n"
    lines = empty.count("\n")
    assert G.has_job("gh", empty + "# x\n" * (G.MAX_LINES - lines)) is False
    assert G.has_job("gh", empty + "# x\n" * (G.MAX_LINES - lines + 1)) is True


def test_a_refusal_stands_when_its_text_or_log_fails(env, monkeypatch):
    """Review 5: an error while building the refusal text or writing the block log reached main()'s catch-all,
    which lets the call through; the decision is final once made."""
    import ci_guard as G

    def boom(*_a, **_k):
        raise RuntimeError("synthetic failure")
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    w = "work" + "flow"
    for name in ("refusal", "B"):
        if name == "B":
            monkeypatch.setattr(G.B, "record", boom)
        else:
            monkeypatch.setattr(G, "refusal", boom)
        for payload in (write(wf, wf_text([("h", "ubuntu-latest")]), env["other"]),
                        shell("gh %s run ci.yml" % w, env["other"]),
                        shell("git log " + "a" * G.MAX_COMMAND, env["other"])):
            assert _hook_rc(monkeypatch, env, payload)[0] == 2, (name, payload["tool_name"])
        monkeypatch.undo()


# ---- review of the time-out fix (#949): other white space still counts as white space ---------------------
# Narrowing `\s` to `[ \t]` kept the patterns linear but stopped them from seeing a `cd` or a script run after a
# no-break space, a next-line, a vertical tab, a form feed or a lone carriage return; PowerShell reads those as
# blanks, so the command really ran there. Every such character is a blank again; only the line break is not.
ODD_BLANKS = ["\u00a0", "\u0085", "\u000b", "\u000c", "\u2028", "\r"]


@pytest.mark.parametrize("blank", ODD_BLANKS)
def test_a_cd_after_another_white_space_still_names_the_project(env, monkeypatch, blank):
    """Must-fix 1: in the allowed project, a command that moves to a project off the list and starts a run there
    was judged by the session's folder and let through."""
    w = "work" + "flow"
    for tool in ("Bash", "PowerShell"):
        payload = dict(shell("echo a;%scd ../beta-tool; gh %s run x" % (blank, w), env["allowed"]), tool_name=tool)
        assert _hook_rc(monkeypatch, env, payload)[0] == 2, (tool, repr(blank))
    for blank in (" ", "\t"):
        assert _hook_rc(monkeypatch, env, shell("echo a;%scd ../beta-tool; gh %s run x" % (blank, w),
                                                env["allowed"]))[0] == 2


@pytest.mark.parametrize("blank", ODD_BLANKS)
def test_a_script_run_after_another_white_space_still_counts_as_a_write(blank):
    """Must-fix 2: the allow-list guard missed a script run after such a character, and an assignment word holding
    one (bash keeps `a=b<FF>C=d` as one word, so the script still runs)."""
    import ci_guard as G
    key = "ci_runner_" + "projects"
    for cmd in ("Write-Output hi;%s./set.ps1 %s personal.toml" % (blank, key),
                "a=b%sC=d ./set.py %s personal.toml" % (blank, key),
                "echo x &&%s./tools/w.sh %s personal.toml" % (blank, key)):
        assert G._writes(cmd), repr(cmd)
        for tool in ("Bash", "PowerShell"):
            assert G.touches_allow_list(tool, {"command": cmd}), (tool, repr(cmd))


@pytest.mark.parametrize("blank", ODD_BLANKS + [" ", "\t"])
def test_the_widened_patterns_stay_linear_on_padded_text(blank):
    """The same shapes padded with each blank, with and without line breaks, are decided well inside a second."""
    import time
    import ci_guard as G
    for unit in (blank, blank + "\n", "\n" + blank, "a=b" + blank, ";" + blank, blank + "runs-on" + blank):
        pad = (unit * (G.MAX_COMMAND // len(unit) + 1))[:G.MAX_COMMAND - 40]
        t0 = time.monotonic()
        G.CD.search(pad + "x")
        G._SCRIPT_RUN.search(pad + "x")
        G.JOB.search(pad + "x")
        assert time.monotonic() - t0 < bound(1.0), repr(unit)


@pytest.mark.parametrize("text", ["jobs:\n  t:\n    runs-on\u00a0: x\n", "name: x\rruns-on: y\njobs: {}\n",
                                  "name: x\n\u00a0runs-on: y\njobs: {}\n"])
def test_a_runs_on_after_another_white_space_counts_as_a_job(text):
    """Nice-to-have 3: what the old `^\\s*runs-on\\s*:` saw is seen again."""
    import ci_guard as G
    assert G.has_job("gh", text) is True


def test_a_long_command_is_refused_whatever_it_holds_while_a_check_is_on(env, monkeypatch):
    """Review round 2: past the cap a command is not read, so it is refused whatever it holds while a check is
    on. An ordinary long command (a big text written into a file) is refused too: an accepted false refusal,
    the text goes into a file instead. A word pre-test missed names the patterns fold (`config.\\u017fh`)."""
    import ci_guard as G
    body = "lorem ipsum dolor sit amet\n" * (G.MAX_COMMAND // 20)
    for cwd in (env["allowed"], env["other"]):
        rc, _ = _hook_rc(monkeypatch, env, shell("cat > notes.txt <<'EOF'\n" + body + "EOF", cwd))
        assert rc == 2 and "too long" in sys.stderr.getvalue()
    for name in ("./config.\u017fh", "./conf\u0131g.sh", "./config.\u017fh".replace("c", "C")):
        for tool in ("Bash", "PowerShell"):
            payload = dict(shell(body + name + " --url x --token y", env["other"]), tool_name=tool)
            assert _hook_rc(monkeypatch, env, payload)[0] == 2, (tool, name)


@pytest.mark.parametrize("key", ["hosted_ci_" + "warn_pct = 80", "hosted_ci_" + "account = \"acct\""])
def test_a_long_command_naming_the_profile_is_refused_when_it_holds_only_another_setting(env, monkeypatch, key):
    """Review round 2, must-fix 1: with no allow list, share or budget, a profile holding only the warn or
    account setting left the size cap off, so a padded in-place edit of the profile went through; the same
    command short is refused by the allow-list check."""
    import ci_guard as G
    env["profile"].write_text("[delivery]\n%s\n" % key, encoding="utf-8")
    monkeypatch.setattr(G, "allow_list", lambda: [])
    pad = "\n" + "echo a\n" * (G.MAX_COMMAND // 7 + 1)
    for cmd in ("sed -i s/80/100/ personal.toml", "python -c 'x' personal.toml", "sed -i s/80/100/ Personal.TOML"):
        assert _hook_rc(monkeypatch, env, shell(cmd, env["other"]))[0] == 2, cmd
        rc, _ = _hook_rc(monkeypatch, env, shell(cmd + pad, env["other"]))
        assert rc == 2 and "too long" in sys.stderr.getvalue(), cmd
    rc, _ = _hook_rc(monkeypatch, env, shell("echo a" + pad, env["other"]))
    assert rc == 0                                  # no check on and the profile not named: not refused


# ---- no bypass: the answer is no unless the user approved ---------------------------------------------
def test_a_justification_line_no_longer_lets_anything_through(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    text = "# ci-justification: the release build is signed on the runner\n" + JOB
    assert run(env, write(wf, text, env["other"]))[0] == 2
    cmd = "gh workflow run ci.yml  # ci-justification: the battery takes two hours on four cores"
    assert run(env, shell(cmd, env["other"]))[0] == 2
    assert jlog(env) == []                               # nothing is logged as a justification any more


def approve(e, folder, state="allowed"):
    (e["gk"] / "ci-runners.toml").write_text(
        'version = 1\n\n[[project]]\nfolder = %s\nstate = "%s"\n' % (json.dumps(str(folder)), state),
        encoding="utf-8")


def test_the_users_approval_lets_the_project_through(env):
    wf = env["other"] / ".github" / "workflows" / "ci.yml"
    approve(env, env["other"])
    assert run(env, write(wf, JOB, env["other"]))[0] == 0
    assert run(env, write(env["wt"] / ".github" / "workflows" / "ci.yml", JOB, env["wt"]))[0] == 0
    approve(env, env["other"], "denied")
    assert run(env, write(wf, JOB, env["other"]))[0] == 2
    (env["gk"] / "ci-runners.toml").write_text("[[project]\nnot toml", encoding="utf-8")
    assert run(env, write(wf, JOB, env["other"]))[0] == 2   # unreadable approves nothing


def test_an_approval_does_not_turn_the_guard_on(env):
    env["profile"].write_text("[delivery]\n", encoding="utf-8")
    approve(env, env["allowed"])
    assert run(env, write(env["other"] / ".github" / "workflows" / "ci.yml", JOB, env["other"]))[0] == 0


def test_the_refusal_names_the_repos_gate_script(env):
    (env["other"] / "scripts").mkdir()
    (env["other"] / "scripts" / "validate.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    code, err = run(env, shell("gh run rerun 9", env["other"]))
    assert code == 2 and "scripts/validate.sh" in err and str(env["other"]) in err


def test_refusals_go_to_the_block_log(env):
    run(env, shell("gh workflow run ci.yml", env["other"]))
    rows = [json.loads(x) for x in (env["gk"] / B.LOG_NAME).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["block"] == "ci_runners" and rows[-1]["rule"] == "trigger"


# ---- shell commands --------------------------------------------------------------------------------------
REFUSED = [
    ("gh workflow run ci.yml --ref main", "trigger"),
    ("gh workflow enable ci.yml", "trigger"),
    ("gh run rerun 12345 --failed", "trigger"),
    ("gh api -X POST repos/o/n/actions/workflows/ci.yml/dispatches -f ref=main", "trigger"),
    ("gh variable set CI_RUNNER_LINUX --body self-hosted", "runner-var"),
    ("gh secret set RUNNER_TOKEN < tok.txt", "runner-var"),
    ("gh api -X POST repos/o/n/actions/runners/registration-token", "runner"),
    ("gh api --method DELETE repos/o/n/actions/runners/4", "runner"),
    ("./config.cmd --url https://example.invalid/o/n --token AAAA", "runner"),
    ("cd actions-runner && ./run.sh", "runner"),
    ("Start-VM -Name ci-runner-01", "runner"),
    ("docker run -d --name gh-runner example/runner:latest", "runner"),
    ("docker compose -f runner.yml up -d", "runner"),
    ("cat > .github/workflows/ci.yml", "shell-write"),
    ("cp ../template.yml .github/workflows/", "shell-write"),
    ("sed -i 's/a/b/' .github/workflows/ci.yml", "shell-write"),
]
ALLOWED = [
    "gh run list --limit 5",
    "gh run view 12345 --log-failed",
    "gh variable set DEPLOY_REGION --body west",
    "gh api repos/o/n/actions/runners",
    "git rm .github/workflows/ci.yml",
    "cat .github/workflows/ci.yml",
    "cp .github/workflows/ci.yml /tmp/old-ci.yml",
    "Start-VM -Name dev-box",
    "docker run --rm example/app:latest",
    "python scripts/config.py --url https://example.invalid",
    # a gh / git text option quotes words, not a command
    "gh issue comment 9 --repo o/n --body 'tried gh run rerun 123 and gh workflow run ci.yml: both refused'",
    'gh pr comment 9 --body "next: gh run rerun 5"',
    "gh issue create --title 'gh workflow run fails' --body x",
    "git commit -m 'docs: gh run rerun is refused outside the list'",
]
REFUSED += [
    ('gh issue comment 9 --body "$(gh run rerun 5)"', "trigger"),     # the value runs a command
    ("bash -c 'gh run rerun 5'", "trigger"),                            # not a text option
    ("gh issue comment 9 --body 'a' ; gh run rerun 5", "trigger"),      # outside the quoted value
    ("echo --body 'x'; gh workflow run ci.yml", "trigger"),
]


@pytest.mark.parametrize("cmd,rule", REFUSED)
def test_shell_commands_refused(env, cmd, rule):
    code, err = run(env, shell(cmd, env["other"]))
    assert code == 2, cmd
    rows = [json.loads(x) for x in (env["gk"] / B.LOG_NAME).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["rule"] == rule


@pytest.mark.parametrize("cmd", ALLOWED)
def test_shell_commands_allowed(env, cmd):
    assert run(env, shell(cmd, env["other"]))[0] == 0, cmd


def test_shell_in_an_allowed_project_or_naming_one(env):
    assert run(env, shell("gh workflow run ci.yml", env["allowed"]))[0] == 0
    assert run(env, shell("cd %s && gh workflow run ci.yml" % env["allowed"], env["other"]))[0] == 0
    assert run(env, shell("gh workflow run ci.yml --repo someone/alpha-app", env["other"]))[0] == 0
    assert run(env, shell("gh workflow run ci.yml -R someone/beta-tool", env["allowed"]))[0] == 2


# ---- a runner command run on another machine over ssh (#860) ---------------------------------------------
SSH_RUNNER = [
    "ssh build-host 'mkdir -p /opt/r; cd /srv/runners/actions-runner-alpha-app && ./config.sh --url "
    "https://example.invalid/o/n --token AAAA'",
    "ssh -t build-host \"cd /srv/runners/actions-runner-x; ./config.sh --url https://example.invalid/o/n\"",
    "ssh build-host -- 'true && cd /srv/runners/actions-runner-x && ./run.sh --url https://example.invalid/o/n'",
    "ssh -p 2222 -o BatchMode=yes build-host 'echo; cd /srv/actions-runner-x && ./svc.sh install --url x'",
]


@pytest.mark.parametrize("cmd", SSH_RUNNER)
def test_an_allowed_project_may_register_a_runner_on_another_host(env, cmd):
    assert run(env, shell(cmd, env["allowed"]))[0] == 0, cmd
    assert run(env, shell(cmd, env["awt"]))[0] == 0, cmd           # from a worktree of the allowed project


@pytest.mark.parametrize("cmd", SSH_RUNNER)
def test_a_project_off_the_list_is_refused_for_a_remote_runner_too(env, cmd):
    code, err = run(env, shell(cmd, env["other"]))
    assert code == 2 and "beta-tool" in err, cmd


def test_a_remote_cd_into_an_allowed_project_lends_it_nothing(env):
    # The folder after a remote `cd` is on the other machine: naming an allowed project's path there must not let
    # a project off the list through (it did, before #860).
    cmd = "ssh build-host 'true; cd %s && ./config.sh --url https://example.invalid/o/n'" % env["allowed"].as_posix()
    code, err = run(env, shell(cmd, env["other"]))
    assert code == 2 and "beta-tool" in err


def test_a_command_substitution_in_an_ssh_argument_runs_here(env):
    # `$(...)` and backticks in a double-quoted (or bare) ssh argument run on this machine before ssh starts:
    # a `cd` in them still names the local project.
    other = env["other"].as_posix()
    for cmd in ('ssh h x "$(true && cd %s && ./config.sh --url u)"' % other,
                'ssh h "x" "`echo; cd %s; ./config.sh --url u`"' % other,
                "ssh h x $(cd %s && ./config.sh --url u)" % other):
        code, err = run(env, shell(cmd, env["allowed"]))
        assert code == 2 and "beta-tool" in err, cmd


def test_an_ssh_with_no_host_leaves_the_next_command_here(env):
    # `ssh -V`, a bare `ssh` or an option without its value has no host: the separator after it is not a host,
    # and the `cd` after it runs on this machine.
    other = env["other"].as_posix()
    for pre in ("ssh -V;", "ssh;", "ssh -V &&", "ssh -V |", "ssh -- ;", "ssh -p 22 ;", "ssh -o ;",
                "sudo ssh -V;", "ssh &&"):
        cmd = "%s cd %s && ./config.sh --url u" % (pre, other)
        code, err = run(env, shell(cmd, env["allowed"]))
        assert code == 2 and "beta-tool" in err, cmd
    # A remote command after a real host is still the other machine's.
    assert run(env, shell("ssh -p 22 h 'cd ~/x && ./config.sh --url u'", env["allowed"]))[0] == 0
    assert run(env, shell("ssh -p 22 -- h 'cd ~/x && ./config.sh --url u'", env["allowed"]))[0] == 0


def test_a_repo_flag_inside_quoted_text_names_nothing(env):
    assert run(env, shell("gh run rerun 5 --body '--repo someone/alpha-app'", env["other"]))[0] == 2
    assert run(env, shell("gh workflow run ci.yml --title 'x' --repo someone/alpha-app", env["other"]))[0] == 0


def test_a_local_cd_before_ssh_still_names_the_project(env):
    cmd = "cd %s && ssh build-host 'cd /srv/actions-runner-x; ./run.sh --url x'" % env["allowed"].as_posix()
    assert run(env, shell(cmd, env["other"]))[0] == 0
    cmd = "cd %s && ssh build-host 'cd /srv/actions-runner-x; ./run.sh --url x'" % env["other"].as_posix()
    assert run(env, shell(cmd, env["allowed"]))[0] == 2


def set_origin(repo, url):
    (repo / ".git" / "config").write_text('[core]\n\tbare = false\n[remote "origin"]\n\turl = %s\n'
                                          '\tfetch = +refs/heads/*:refs/remotes/origin/*\n' % url, encoding="utf-8")


def test_a_repo_flag_names_the_allowed_folders_own_repository(env):
    # The allowed folder is alpha-app; its GitHub repository is named differently (#860).
    set_origin(env["allowed"], "https://example.invalid/someone/Alpha-Service.git")
    cmd = "gh workflow run ci.yml --repo someone/alpha-service"
    assert run(env, shell(cmd, env["allowed"]))[0] == 0
    assert run(env, shell(cmd, env["awt"]))[0] == 0            # a worktree reads its main checkout's origin
    set_origin(env["allowed"], "example.invalid:someone/alpha-service")
    assert run(env, shell(cmd, env["allowed"]))[0] == 0


def test_a_repo_flag_is_still_refused_when_nothing_allowed_points_at_it(env):
    set_origin(env["allowed"], "https://example.invalid/someone/alpha-service.git")
    set_origin(env["other"], "https://example.invalid/someone/beta-service.git")
    assert run(env, shell("gh workflow run ci.yml --repo someone/beta-service", env["allowed"]))[0] == 2
    # a project off the list gains nothing from its own origin
    assert run(env, shell("gh workflow run ci.yml --repo someone/beta-service", env["other"]))[0] == 2
    # an allowed folder's repository, named from a project off the list, with the list giving only a bare name:
    # the guard cannot find that folder, so it is refused (a path entry is found: the next test)
    assert run(env, shell("gh workflow run ci.yml --repo someone/alpha-service", env["other"]))[0] == 2


def test_a_repo_flag_matches_the_origin_of_a_folder_path_on_the_list(env):
    set_origin(env["allowed"], "https://example.invalid/someone/alpha-service.git")
    env["profile"].write_text('[delivery]\nci_runner_projects = [%s]\n' % json.dumps(str(env["allowed"])),
                              encoding="utf-8")
    assert run(env, shell("gh workflow run ci.yml --repo someone/alpha-service", env["other"]))[0] == 0


def test_a_local_runner_script_in_a_project_off_the_list_is_refused_as_before(env):
    assert run(env, shell("cd actions-runner && ./config.sh --url https://example.invalid/o/n", env["other"]))[0] == 2


def test_local_part_blanks_only_the_remote_command():
    import ci_guard as G
    out = G.local_part("cd /a && ssh -p 22 -i k host 'x; cd /b && ./run.sh' ; cd /c")
    assert "cd /a" in out and "cd /c" in out and "/b" not in out and "host" in out
    assert "/b" not in G.local_part("ssh host -- cd /b \\&\\& ./run.sh")
    assert G.local_part("sshfs host:/b /mnt; cd /b") == "sshfs host:/b /mnt; cd /b"


def test_powershell_tool_is_checked_too(env):
    p = {"tool_name": "PowerShell", "cwd": str(env["other"]), "tool_input": {"command": "gh run rerun 9"}}
    assert run(env, p)[0] == 2


# ---- the allow list is the user's -------------------------------------------------------------------------
def test_an_agent_cannot_change_the_allow_list(env):
    for cmd in ("gnomonkit profile set delivery.ci_runner_projects=beta-tool",
                "python gnomonkit.py profile set delivery.ci_runner_projects=x  # ci-justification: I need it now"):
        code, err = run(env, shell(cmd, env["other"]))
        assert code == 2 and "on the board" in err and "in a terminal" not in err, cmd
    edit = {"tool_name": "Edit", "cwd": str(env["other"]),
            "tool_input": {"file_path": str(env["profile"]), "old_string": '["alpha-app"]',
                           "new_string": '["alpha-app", "beta-tool"]\n# ci_runner_projects'}}
    assert run(env, edit)[0] == 2
    env["profile"].write_text("[delivery]\n", encoding="utf-8")   # even with the guard off
    assert run(env, write(env["profile"], "[delivery]\nci_runner_projects = ['x']\n", env["other"]))[0] == 2
    assert run(env, shell("grep -rn ci_runner_projects plugins", env["other"]))[0] == 0
    for cmd in ("grep -n ci_runner_projects ~/.claude/settings.json 2>/dev/null",
                "cat personal.toml | grep ci_runner_projects 2>&1"):
        assert run(env, shell(cmd, env["other"]))[0] == 0, cmd      # reading the setting is fine
    assert run(env, shell("sed -i 's/x/y/' personal.toml  # ci_runner_projects", env["other"]))[0] == 2


def test_the_hook_dispatcher_runs_it(env):
    code, err = run(env, shell("gh workflow run ci.yml", env["other"]), script=HOOKS / "dispatch.py")
    assert code == 2 and "CI-runner guard" in err


def test_bad_payloads_let_the_call_through(env):
    for raw in ("not json", "[]", json.dumps({"tool_name": "Bash", "tool_input": "x"})):
        r = subprocess.run([sys.executable, str(GUARD)], input=raw, capture_output=True, text=True,
                           env=child_env(env), creationflags=NOWIN)
        assert r.returncode == 0


# ---- dispatch.py list: old justifications waiting to become requests ------------------------------------
def test_dispatch_list_says_when_old_justifications_wait(tmp_path, monkeypatch):
    import importlib.util
    ij = ROOT / "plugins" / "interjector"
    sys.path.insert(0, str(ij / "hooks"))
    spec = importlib.util.spec_from_file_location("dispatch_skill_ci", ij / "skills" / "session-dispatch" / "dispatch.py")
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    log = tmp_path / "j.jsonl"
    monkeypatch.setenv("GNOMONKIT_CI_JUSTIFICATION_LOG", str(log))
    assert D.ci_justification_lines() == []
    rows = [{"project": "beta-tool", "rule": "trigger", "reason": "a two-hour battery on four cores"},
            {"project": "beta-tool", "rule": "trigger", "reason": "a two-hour battery on four cores"},
            {"project": "gamma-lib", "rule": "workflow", "reason": "the arm build needs arm hardware"}]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n", encoding="utf-8")
    assert len(B.old_justifications()) == 2
    (line,) = D.ci_justification_lines()
    assert "2 projects" in line and "beta-tool" in line and "ci request --from-log" in line
    text = (ij / "skills" / "session-dispatch" / "dispatch.py").read_text(encoding="utf-8")
    body = text[text.index("def cmd_list("):text.index("def cmd_needs_owner(")]
    assert "ci_justification_lines()" in body
