"""Reserved hosted-CI shares (#839): the usage report, each project's state, the guard's refusal, the health check
and the board.

Synthetic data only: made-up accounts, repositories and usage reports under a temp dir; no network (gh is never
called: the tests hand in a runner, or keep a fresh report so none is read).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "plugins" / "core" / "hooks"
IJ = ROOT / "plugins" / "interjector"
GUARD = HOOKS / "ci_guard.py"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
for p in (str(HOOKS), str(IJ)):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_cibudget as CB  # noqa: E402
from timing_bounds import bound  # noqa: E402

ACCOUNT = "example-account"
MAIL = "t" + "@" + "example.invalid"   # built at runtime: no address in the source
HOSTED = "name: checks\non: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
SELF = "name: checks\non: [pull_request]\njobs:\n  test:\n    runs-on: [self-hosted, linux]\n    steps:\n      - run: make\n"


def item(repo, minutes, sku="Actions Linux", product="Actions", unit="Minutes", gross=None):
    return {"date": "2026-01-02", "product": product, "sku": sku, "quantity": minutes, "unitType": unit,
            "pricePerUnit": 0.008, "grossAmount": gross if gross is not None else minutes * 0.008,
            "discountAmount": 0, "netAmount": 0, "repositoryName": ACCOUNT + "/" + repo if repo else ""}


@pytest.fixture
def home(tmp_path, monkeypatch):
    gk = tmp_path / "gk"
    gk.mkdir()
    prof = tmp_path / "personal.toml"
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(prof))
    return {"gk": gk, "profile": prof, "tmp": tmp_path}


def profile(h, shares=("alpha-app=100", "beta-tool=50"), total=None, account=ACCOUNT, warn=None, extra=""):
    lines = ["[delivery]", "hosted_ci_shares = %s" % json.dumps(list(shares))]
    if account:
        lines.append('hosted_ci_account = "%s"' % account)
    if total is not None:
        lines.append("hosted_minutes_budget = %d" % total)
    if warn is not None:
        lines.append("hosted_ci_warn_pct = %d" % warn)
    h["profile"].write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")


def keep_report(h, repos_items, now=None, account=ACCOUNT, fetched=None, error=""):
    """A kept report, so nothing reads the account again (`fetched`: when its last good read was, default now)."""
    now = time.time() if now is None else now
    y, m = CB.month_of(now)
    data = {"account": account, "month": "%04d-%02d" % (y, m), "fetched": now if fetched is None else fetched,
            "tried": now, "error": error,
            "repos": CB.summarise({"usageItems": repos_items})}
    (h["gk"] / CB.CACHE_NAME).write_text(json.dumps(data), encoding="utf-8")


# ---- settings and the report --------------------------------------------------------------------------------
def test_shares_parse_from_a_list_or_text_and_drop_bad_items():
    assert CB.parse_shares(["Alpha-App=100", "owner/beta-tool = 50", "broken", "gamma=x", "=5"]) == \
        {"alpha-app": 100, "beta-tool": 50}
    assert CB.parse_shares("alpha-app=10; beta-tool=20") == {"alpha-app": 10, "beta-tool": 20}
    assert CB.parse_shares(None) == {}


def test_settings_read_the_profile(home):
    profile(home, total=500, warn=90, account="org:example-org")
    s = CB.settings()
    assert s == {"account": "example-org", "org": True, "shares": {"alpha-app": 100, "beta-tool": 50},
                 "total": 500, "warn_pct": 90}
    assert CB.endpoint(s, 2026, 3) == "/organizations/example-org/settings/billing/usage?year=2026&month=3"
    assert CB.endpoint(dict(s, org=False, account="someone"), 2026, 12).startswith("/" + "users" + "/someone/")


def test_summarise_counts_actions_minutes_with_the_allowance_multipliers():
    rep = {"usageItems": [item("alpha-app", 10), item("alpha-app", 3, sku="Actions Windows"),
                          item("alpha-app", 1, sku="Actions macOS 3-core"),
                          item("alpha-app", 99, product="Packages", unit="GigabyteHours"),
                          item("beta-tool", 7), "junk", item("", 2)]}
    got = CB.summarise(rep)
    assert got["alpha-app"]["minutes"] == 10 + 6 + 10 and got["alpha-app"]["raw"] == 14
    assert got["beta-tool"]["minutes"] == 7 and got[""]["minutes"] == 2


def test_report_states_and_the_pool(home):
    profile(home, total=300, warn=80)
    keep_report(home, [item("alpha-app", 85), item("beta-tool", 60), item("gamma-lib", 40), item("delta-svc", 30)])
    rep = CB.report()
    rows = {r["project"]: r for r in rep["rows"]}
    assert rows["alpha-app"]["state"] == "near" and rows["alpha-app"]["pct"] == 85
    assert rows["beta-tool"]["state"] == "over"
    assert rep["pool"]["share"] == 150 and rep["pool"]["used"] == 70 and rep["pool"]["state"] == "ok"
    assert rep["pool"]["repos"] == ["delta-svc", "gamma-lib"]
    assert any("near" in line for line in CB.lines(rep))


def test_a_project_without_a_share_draws_only_on_the_pool(home):
    profile(home, total=160)                       # shares take 150: the pool is 10
    keep_report(home, [item("gamma-lib", 12)])
    assert CB.check(ACCOUNT + "/gamma-lib", fetch=False)["state"] == "over"
    assert CB.check("alpha-app", fetch=False)["state"] == "ok"     # its reserved share is untouched


def test_no_total_means_projects_without_a_share_are_not_limited(home):
    profile(home)
    keep_report(home, [item("gamma-lib", 5000)])
    assert CB.check(ACCOUNT + "/gamma-lib", fetch=False)["state"] == "off"
    assert CB.report()["pool"]["state"] == "off"


def test_unknown_without_an_account_or_a_report_for_this_month(home):
    profile(home, account="")
    assert CB.check("alpha-app", fetch=False)["state"] == "unknown"
    profile(home)
    keep_report(home, [item("alpha-app", 500)], now=time.time() - 40 * 86400)   # last month's report
    assert CB.check("alpha-app", fetch=False)["state"] == "unknown"


def test_off_with_no_shares(home):
    home["profile"].write_text("[delivery]\n", encoding="utf-8")
    assert CB.check("alpha-app")["state"] == "off"
    assert CB.report()["state"] == "off"


class Runner:
    def __init__(self, code=0, out=None, err=""):
        self.calls, self.code, self.out, self.err = [], code, out, err

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.code, json.dumps(self.out or {}), self.err)


def test_refresh_reads_the_report_keeps_it_and_waits_before_reading_again(home):
    profile(home)
    run = Runner(out={"usageItems": [item("alpha-app", 120)]})
    now = time.time()
    got = CB.refresh(now=now, runner=run)
    assert len(run.calls) == 1 and run.calls[0][:2] == ["gh", "api"]
    assert run.calls[0][-1].startswith("/users/%s/settings/billing/usage?year=" % ACCOUNT)
    assert got["repos"]["alpha-app"]["minutes"] == 120 and not got["error"]
    assert json.loads((home["gk"] / CB.CACHE_NAME).read_text(encoding="utf-8"))["fetched"] == now
    CB.refresh(now=now + 60, runner=run)
    assert len(run.calls) == 1                          # still fresh
    CB.refresh(now=now + CB.REFRESH_S + 1, runner=run)
    assert len(run.calls) == 2
    assert CB.check("alpha-app", now=now + CB.REFRESH_S + 2, runner=run)["state"] == "over"


def test_a_failed_read_keeps_the_last_report_and_records_the_error(home):
    profile(home)
    now = time.time()
    CB.refresh(now=now, runner=Runner(out={"usageItems": [item("alpha-app", 20)]}))
    bad = Runner(code=1, err="HTTP 403: needs billing scope")
    got = CB.refresh(now=now + CB.REFRESH_S + 1, runner=bad)
    assert "403" in got["error"] and got["repos"]["alpha-app"]["minutes"] == 20
    CB.refresh(now=now + CB.REFRESH_S + 60, runner=bad)
    assert len(bad.calls) == 1                          # waits RETRY_S before trying again
    assert "403" in CB.report(now=now + CB.REFRESH_S + 60)["error"]


# ---- the guard ----------------------------------------------------------------------------------------------
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL=MAIL, GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL=MAIL)


def git(folder, *argv):
    subprocess.run(["git", "-C", str(folder), *argv], check=True, capture_output=True, env=GIT_ENV,
                   creationflags=NOWIN)


def repo(h, name, workflow=HOSTED, message="a change", origin=None):
    root = h["tmp"] / "projects" / name
    (root / ".github" / "workflows").mkdir(parents=True)
    if workflow is not None:
        (root / ".github" / "workflows" / "ci.yml").write_text(workflow, encoding="utf-8")
    else:
        (root / "README.md").write_text("synthetic\n", encoding="utf-8")     # something to commit
    for argv in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", message]):
        git(root, *argv)
    if origin:
        git(root, "remote", "add", "origin", "https://example.invalid/%s/%s.git" % (ACCOUNT, origin))
    return root


def guard(h, cmd, cwd, tool="Bash"):
    payload = {"session_id": "sess-synthetic-0002", "tool_name": tool, "cwd": str(cwd),
               "tool_input": {"command": cmd} if tool in ("Bash", "PowerShell") else cmd}
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    env.update(GNOMONKIT_HOME=str(h["gk"]), GNOMONKIT_PERSONAL_PROFILE=str(h["profile"]))
    r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", env=env, creationflags=NOWIN)
    return r.returncode, r.stdout, r.stderr


def test_a_push_past_the_share_is_refused_and_says_why(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    code, _out, err = guard(home, "git push -u origin feat/x", root)
    assert code == 2
    assert "alpha-app" in err and "reserved share" in err and "locally" in err and "[skip ci]" in err
    assert "delivery.hosted_ci_shares" in err
    assert guard(home, "gh pr create --fill", root)[0] == 2
    assert guard(home, "gh run rerun 12345", root)[0] == 2


def test_other_projects_keep_their_share(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, "git push", repo(home, "beta-tool"))[0] == 0


def test_a_push_that_starts_no_hosted_run_passes(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100), item("beta-tool", 100)])
    assert guard(home, "git push", repo(home, "alpha-app", workflow=SELF))[0] == 0
    assert guard(home, "git push", repo(home, "beta-tool", message="docs only [skip ci]"))[0] == 0


def test_a_workflow_run_named_by_repo_is_checked_from_anywhere(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    code, _o, err = guard(home, "gh workflow run ci.yml --repo %s/alpha-app" % ACCOUNT, home["tmp"])
    assert code == 2 and "alpha-app" in err
    assert guard(home, "cd %s && git push" % repo(home, "alpha-app").as_posix(), home["tmp"])[0] == 2


def test_near_the_share_passes_with_a_note_for_the_session(home):
    profile(home)
    keep_report(home, [item("alpha-app", 85)])
    code, out, _err = guard(home, "git push", repo(home, "alpha-app"))
    assert code == 0
    ctx = json.loads(out)["hookSpecificOutput"]
    assert ctx["hookEventName"] == "PreToolUse" and "near its reserved share" in ctx["additionalContext"]


def test_nothing_is_refused_when_the_use_is_unknown(home):
    profile(home, account="")
    assert guard(home, "git push", repo(home, "alpha-app"))[0] == 0


def test_agents_cannot_change_the_shares(home):
    profile(home)
    code, _o, err = guard(home, {"file_path": str(home["profile"]), "old_string": "alpha-app=100",
                                 "new_string": "alpha-app=100000\nhosted_ci_shares = []"}, home["tmp"], tool="Edit")
    assert code == 2 and "billing account" in err
    assert guard(home, 'gnomonkit profile set delivery.hosted_ci_shares="alpha-app=9999"', home["tmp"])[0] == 2
    assert guard(home, "gnomonkit pref set delivery.hosted_minutes_budget=99999 --toml x.toml", home["tmp"])[0] == 2


def test_reading_a_file_that_names_a_setting_is_not_a_write(home):
    profile(home)
    for cmd in ("grep -n hosted_ci_shares -A3 plugins/core/hooks/gk_prefs_catalogue.py docs/x.toml",
                "grep -n ci_runner_projects -B2 -A10 gk_prefs_catalogue.py settings.json"):
        assert guard(home, cmd, home["tmp"])[0] == 0, cmd
    assert guard(home, "cat personal.toml | python -c 'import sys' hosted_ci_shares", home["tmp"])[0] == 2


def test_profile_unset_and_interpreter_spellings_cannot_change_the_shares(home):
    profile(home)
    pyexe = '"C:/Program Files/Python312/python.exe"'
    for cmd in ("gnomonkit profile unset delivery.hosted_ci_shares",
                "FOO=1 python -c 'open(\"personal.toml\",\"w\")' hosted_ci_shares",
                "sudo python3 edit.py personal.toml hosted_ci_shares",
                "powershell.exe -Command \"[IO.File]::WriteAllText('personal.toml', 'x')\" hosted_ci_account",
                "& %s -c 'x' personal.toml hosted_minutes_budget" % pyexe,
                "if true; then node w.js personal.toml hosted_ci_warn_pct; fi"):
        assert guard(home, cmd, home["tmp"])[0] == 2, cmd


def test_the_usage_report_is_a_protected_file(home):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    env.update(GNOMONKIT_HOME=str(home["gk"]), GNOMONKIT_PERSONAL_PROFILE=str(home["profile"]))
    for path in (home["gk"] / CB.CACHE_NAME, home["tmp"] / "elsewhere" / CB.CACHE_NAME):
        g = subprocess.run([sys.executable, str(HOOKS / "grants_guard.py")], capture_output=True, text=True,
                           encoding="utf-8", creationflags=NOWIN, env=env,
                           input=json.dumps({"session_id": "sess-synthetic-0003", "tool_name": "Write",
                                             "cwd": str(home["tmp"]),
                                             "tool_input": {"file_path": str(path), "content": "{}"}}))
        assert g.returncode == 2, (path, g.stderr)


def test_a_worktree_is_judged_by_its_own_head_and_workflows(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app", message="release [skip ci]")
    wt = home["tmp"] / "projects" / "alpha-app.worktrees" / "feat"
    git(root, "worktree", "add", "-q", "-b", "feat", str(wt))
    (wt / "x.txt").write_text("x", encoding="utf-8")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "a feature")
    assert guard(home, "git push", wt)[0] == 2          # the main checkout's [skip ci] does not let it through
    git(wt, "commit", "-q", "--allow-empty", "-m", "docs [skip ci]")
    assert guard(home, "git push", wt)[0] == 0


def test_the_share_follows_the_repository_name_not_the_folder(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    code, _o, err = guard(home, "git push", repo(home, "my-clone", origin="alpha-app"))
    assert code == 2 and "alpha-app" in err


def test_only_real_pushes_and_runs_count(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    for cmd in ("git push --dry-run", "git push origin --delete feat/x", "git push origin :feat/x",
                'git commit -m "docs: explain git push"', "echo git push", 'grep "git push" notes.md',
                'gh issue create --title "the workflow run fails"'):
        assert guard(home, cmd, root)[0] == 0, cmd
    for cmd in ("git --no-pager push", "git -C . push origin main", "gh -R %s/alpha-app pr create" % ACCOUNT,
                "git status && git push", "FOO=1 git push"):
        assert guard(home, cmd, root)[0] == 2, cmd


def test_removing_the_shares_with_the_file_tools_is_refused(home):
    profile(home)
    old = home["profile"].read_text(encoding="utf-8")
    shares_line = next(line for line in old.splitlines() if line.startswith("hosted_ci_shares"))
    edit = {"file_path": str(home["profile"]), "old_string": shares_line + "\n", "new_string": ""}
    assert guard(home, edit, home["tmp"], tool="Edit")[0] == 2
    multi = {"file_path": str(home["profile"]), "edits": [{"old_string": shares_line, "new_string": "# gone"}]}
    assert guard(home, multi, home["tmp"], tool="MultiEdit")[0] == 2
    without = "\n".join(line for line in old.splitlines() if not line.startswith("hosted_ci_shares")) + "\n"
    assert guard(home, {"file_path": str(home["profile"]), "content": without}, home["tmp"], tool="Write")[0] == 2
    # A file that never held a protected setting, and an edit elsewhere in the profile, still pass.
    other = home["tmp"] / "other.toml"
    other.write_text("[x]\na = 1\n", encoding="utf-8")
    assert guard(home, {"file_path": str(other), "content": "[x]\na = 2\n"}, home["tmp"], tool="Write")[0] == 0
    home["profile"].write_text(old + "[style]\nreply_length = \"short\"\n", encoding="utf-8")
    edit = {"file_path": str(home["profile"]), "old_string": 'reply_length = "short"',
            "new_string": 'reply_length = "normal"'}
    assert guard(home, edit, home["tmp"], tool="Edit")[0] == 0


def test_a_push_from_a_subfolder_is_judged_by_the_checkout(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    sub = root / "plugins" / "x"
    sub.mkdir(parents=True)
    assert guard(home, "git push", sub)[0] == 2
    assert guard(home, "cd plugins/x && git push", root)[0] == 2
    wt = home["tmp"] / "projects" / "alpha-app.worktrees" / "feat"
    git(root, "worktree", "add", "-q", "-b", "feat", str(wt))
    (wt / "docs").mkdir()
    assert guard(home, "git push", wt / "docs")[0] == 2
    git(wt, "commit", "-q", "--allow-empty", "-m", "docs [skip ci]")
    assert guard(home, "git push", wt / "docs")[0] == 0     # the worktree's own head, read from its subfolder
    # A checkout with no workflows starts nothing, from a subfolder too.
    quiet = repo(home, "beta-tool", workflow=None)
    (quiet / "src").mkdir()
    keep_report(home, [item("alpha-app", 100), item("beta-tool", 100)])
    assert guard(home, "git push", quiet / "src")[0] == 0


def test_a_commit_in_the_same_line_is_not_judged_by_the_old_head(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app", message="release [skip ci]")
    assert guard(home, "git push", root)[0] == 0
    for cmd in ('git commit -q --allow-empty -m "a feature" && git push',
                "git commit --amend --no-edit; git push",
                "git -C . rebase main && git push",
                # every push of the line is judged, and anything that may commit ends the old head's exemption
                "git push && git commit --amend -m q && git push",
                "./release.sh && git push",
                "npm version patch && git push",
                'git commit -m "docs [skip ci]" && git commit -m "feat" && git push'):
        assert guard(home, cmd, root)[0] == 2, cmd
    for cmd in ("git status && git push", "git fetch -q && git log -1 && git push", "cd . && git push"):
        assert guard(home, cmd, root)[0] == 0, cmd


def test_a_commit_in_the_line_with_the_skip_marker_is_the_head_pushed(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    assert guard(home, 'git commit -q --allow-empty -m "docs [skip ci]" && git push', root)[0] == 0
    assert guard(home, 'git commit -q -m "x $(echo [skip ci])" && git push', root)[0] == 2
    # A dry run first no longer hides the real push after it, and a comment's -n is not a dry run.
    assert guard(home, "git push --dry-run; git push origin feat", root)[0] == 2
    assert guard(home, "git push origin HEAD # -n", root)[0] == 2
    # The marker counts only in the commit's own -m message, run in the folder pushed, with nothing hidden.
    for cmd in ('git commit --amend -m real --author="a <a@b.c> [skip ci]" && git push',
                "git commit --amend --no-edit # [skip ci]\ngit push",
                "echo `git commit --amend -m q` && git push",
                'git -C ../other commit -m "x [skip ci]" && git push',
                'cd .. && git commit -m "x [skip ci]"; cd - && git push'):
        assert guard(home, cmd, root)[0] == 2, cmd
    for cmd in ('git add -A && git commit -q --allow-empty -m "y [skip ci]" && git push',
                'git commit -q --allow-empty -m "docs(ci): y; z [skip ci]" && git push',
                'git log -1 | head -3 && git commit -q --allow-empty -m "[skip ci] x" && git push'):
        assert guard(home, cmd, root)[0] == 0, cmd


def test_file_tools_are_judged_by_what_they_change_in_the_settings(home):
    profile(home, extra="[style]\nreply_length = \"short\"\n")
    p = str(home["profile"])
    old = home["profile"].read_text(encoding="utf-8")
    for edit in ({"old_string": "alpha-app=100", "new_string": "alpha-app=999999"},
                 {"old_string": '["alpha-app=100", "beta-tool=50"]', "new_string": "[]"},
                 {"old_string": "hosted_ci_share", "new_string": "zz"},
                 {"old_string": ACCOUNT, "new_string": "other"}):
        assert guard(home, dict(edit, file_path=p), home["tmp"], tool="Edit")[0] == 2, edit
    # The whole profile rewritten with the shares unchanged and another section added passes; a changed share
    # in a full rewrite does not; a relative path is read against the session's folder.
    assert guard(home, {"file_path": p, "content": old + "[more]\nx = 1\n"}, home["tmp"], tool="Write")[0] == 0
    assert guard(home, {"file_path": p, "content": old.replace("=100", "=900")}, home["tmp"], tool="Write")[0] == 2
    rel = {"file_path": home["profile"].name, "content": old.replace("=100", "=900")}
    assert guard(home, rel, home["tmp"], tool="Write")[0] == 2
    # Re-casing the key removes the setting for the (case-sensitive) reader.
    recased = {"file_path": p, "old_string": "hosted_ci_shares", "new_string": "Hosted_Ci_Shares"}
    assert guard(home, recased, home["tmp"], tool="Edit")[0] == 2
    # Spellings Windows reads as the same file (elsewhere they are other files).
    for name in ((p + ".", p + " ", p + "::$DATA") if os.name == "nt" else ()):
        assert guard(home, {"file_path": name, "content": "[delivery]\n"}, home["tmp"], tool="Write")[0] == 2, name


def test_a_shell_edit_of_the_profile_by_value_is_refused(home):
    profile(home)
    p = home["profile"].as_posix()
    assert guard(home, "sed -i s/alpha-app=100/alpha-app=9999/ %s" % p, home["tmp"])[0] == 2
    assert guard(home, "grep -n alpha %s" % p, home["tmp"])[0] == 0


def test_the_push_is_judged_where_it_runs(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    over, fine = repo(home, "alpha-app"), repo(home, "beta-tool")
    assert guard(home, "git -C %s status && git push" % over.as_posix(), fine)[0] == 0
    assert guard(home, "cd %s && git push" % over.as_posix(), fine)[0] == 2


@pytest.mark.parametrize("workflow,hosted", [
    ("on: [push]\njobs:\n  t:\n    runs-on:\n      group: big\n      labels: ubuntu-latest-4-core\n", True),
    ("on: [push]\njobs:\n  t:\n    uses: someone/x/.github/workflows/ci.yml@v1\n", True),
    ("on: [push]\njobs:\n  t:\n    runs-on: ${{ inputs.big && 'self-hosted' || 'ubuntu-latest' }}\n", True),
    ("on: [push]\njobs:\n  t:\n    runs-on:\n      - self-hosted\n      # a note\n      - linux\n", False),
    ("on:\n  schedule:\n    - cron: '0 3 * * *'\njobs:\n  t:\n    runs-on: ubuntu-latest\n", False),
])
def test_hosted_jobs_are_found_in_every_form(tmp_path, workflow, hosted):
    import ci_guard as CG
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "w.yml").write_text(workflow, encoding="utf-8")
    assert CG.hosted_jobs(str(tmp_path), "push") is hosted


def test_odd_numbers_and_an_empty_pool(home):
    assert CB._int("1e999") is None and CB._int("inf") is None
    profile(home, total=100)                         # the shares take 150: no pool
    keep_report(home, [item("gamma-lib", 1)])
    got = CB.check(ACCOUNT + "/gamma-lib", fetch=False)
    assert got["state"] == "over" and "no pool is left" in got["text"]


# ---- the health check and the board -----------------------------------------------------------------------
def test_health_findings_and_view(home):
    from interjector import board as BD
    from interjector import health as HL
    profile(home, total=200)
    keep_report(home, [item("alpha-app", 90), item("beta-tool", 50), item("gamma-lib", 1)])
    rep = HL.ci_budget(fetch=False)
    f = {x["kind"]: x for x in HL.ci_findings(rep)}
    assert f["ci-share-near"]["project"] == "alpha-app" and "past 80%" in f["ci-share-near"]["text"]
    assert f["ci-share-over"]["project"] == "beta-tool" and "refused" in f["ci-share-over"]["text"]
    assert HL.SEVERITY["ci-share-over"] == "alert"
    v = HL.view({"ran": time.time(), "findings": [], "projects": [], "changes": [], "ci_budget": rep})
    text = "\n".join(HL.lines(v))
    assert "hosted CI shares" in text and "beta-tool used 50" in text
    page = BD._health_section(v)
    assert "Hosted CI shares" in page and "<td>beta-tool</td>" in page and 'class="warn"' in page


def test_health_says_when_the_use_cannot_be_read(home):
    from interjector import health as HL
    profile(home, account="")
    f = HL.ci_findings(HL.ci_budget(fetch=False))
    assert [x["kind"] for x in f] == ["ci-usage-unknown"] and "spending limit" in f[0]["text"]
    home["profile"].write_text("[delivery]\n", encoding="utf-8")
    assert HL.ci_budget(fetch=False) is None and HL.ci_findings(None) == []


def test_ci_usage_command(home):
    profile(home)
    keep_report(home, [item("alpha-app", 10)])
    r = subprocess.run([sys.executable, str(ROOT / "plugins" / "core" / "gnomonkit.py"), "ci", "usage", "--json"],
                       capture_output=True, text=True, encoding="utf-8", env=dict(os.environ), creationflags=NOWIN)
    assert r.returncode == 0, r.stderr
    rep = json.loads(r.stdout)
    assert rep["rows"][0]["project"] == "alpha-app" and rep["rows"][0]["used"] == 10


# ---- review round 4: each finding pinned ----------------------------------------------------------------------
def test_a_repo_flag_counts_only_inside_its_own_gh_command(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    over, fine = repo(home, "alpha-app"), repo(home, "beta-tool")
    # Another command's flag, or one inside a quoted body, does not choose the project judged.
    assert guard(home, "git push origin main && gh run list -R someone/beta-tool", over)[0] == 2
    assert guard(home, 'gh pr create --title t --body "see --repo someone/beta-tool"', over)[0] == 2
    assert guard(home, "git push origin main; gh run view 1 -R %s/alpha-app" % ACCOUNT, fine)[0] == 0


def test_the_project_judged_is_the_one_the_command_acts_on(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    fine = repo(home, "beta-tool")
    git(fine, "remote", "add", "upstream", "https://example.invalid/%s/alpha-app.git" % ACCOUNT)
    for cmd in ("gh api -X POST repos/%s/alpha-app/actions/workflows/ci.yml/dispatches -f ref=main" % ACCOUNT,
                "GH_REPO=%s/alpha-app gh workflow run ci.yml" % ACCOUNT,
                "git push https://example.invalid/%s/alpha-app.git HEAD:main" % ACCOUNT,
                "git push upstream",
                "git push --repo=upstream"):
        code, _o, err = guard(home, cmd, fine)
        assert code == 2 and "alpha-app" in err, cmd
    assert guard(home, "git push", fine)[0] == 0
    # A run sent to another repository from a self-hosted-only checkout is judged by that repository.
    quiet = repo(home, "gamma-lib", workflow=SELF)
    assert guard(home, "gh workflow run ci.yml -R %s/alpha-app" % ACCOUNT, quiet)[0] == 2


@pytest.mark.parametrize("cmd", [
    "timeout 120 git push origin main", "nice git push", "nice -n 5 git push", "xargs git push < /dev/null",
    "! git push", "{ git push; }", "env -u GH_REPO git push", "sudo -u someone git push",
    'bash -c "git push origin main"', "sh -c 'cd . && git push'", "cmd /c git push origin main",
    'pwsh -Command "git push"', "git -c alias.p=push p origin main", 'echo "$(git push)"',
    '"C:/Program Files/GitHub CLI/gh.exe" workflow run ci.yml', "if true; then git push; fi",
])
def test_wrapped_and_launched_pushes_are_judged(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 2, cmd


def test_powershell_launch_forms_are_judged(home):
    import base64
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    enc = base64.b64encode("git push".encode("utf-16-le")).decode()
    for cmd in ('Start-Process git -ArgumentList "push"', "Start-Process -FilePath git -ArgumentList 'push','origin'",
                "powershell -EncodedCommand " + enc, 'Invoke-Expression "git push"'):
        assert guard(home, cmd, root, tool="PowerShell")[0] == 2, cmd


def test_deep_or_long_lines_do_not_block_other_work(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    deep = "git status"
    for _ in range(12):
        deep = "bash -c %s" % json.dumps(deep)
    assert guard(home, deep, root)[0] == 0
    assert guard(home, "echo x; " * 4000 + "git status", root)[0] == 0


@pytest.mark.parametrize("cmd", [
    "gh pr merge 5 --squash", "gh api -X POST repos/%s/alpha-app/actions/jobs/123/rerun" % ACCOUNT,
    "gh api -X POST repos/%s/alpha-app/dispatches -f event_type=go" % ACCOUNT, "gh release create v1",
    "gh api -X PUT repos/%s/alpha-app/pulls/5/merge" % ACCOUNT,
])
def test_merges_job_reruns_dispatches_and_releases_start_runs(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 2, cmd


def test_a_push_starts_nothing_only_when_every_ref_is_deleted(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    assert guard(home, "git push origin :tmpbranch main", root)[0] == 2
    assert guard(home, "git push origin :a :b", root)[0] == 0
    assert guard(home, "git push origin --delete a b", root)[0] == 0
    # The words that start nothing are read quote-aware: a message that names a push is not one.
    for cmd in ('git commit -m "a; git push"', 'echo "(git push)"'):
        assert guard(home, cmd, root)[0] == 0, cmd


def test_skip_ci_holds_only_for_the_head_pushed(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app", message="docs [skip ci]")
    git(root, "branch", "other-branch")
    branch = subprocess.run(["git", "-C", str(root), "branch", "--show-current"], capture_output=True, text=True,
                            creationflags=NOWIN).stdout.strip()
    for cmd in ("git push origin other-branch", "git push origin HEAD~1:main", "git push --all",
                "git push --tags", "gh pr create --head other-branch", "git push origin HEAD other-branch"):
        assert guard(home, cmd, root)[0] == 2, cmd
    for cmd in ("git push", "git push origin HEAD", "git push -u origin %s" % branch,
                "git push origin HEAD:refs/heads/x", "gh pr create --fill"):
        assert guard(home, cmd, root)[0] == 0, cmd


def test_the_pool_holds_only_the_billing_accounts_repositories(home):
    profile(home, shares=("alpha-app=60", "beta-tool=40"), total=100)       # the shares take the whole total
    keep_report(home, [])
    ours = repo(home, "gamma-lib", origin="gamma-lib")
    # No use recorded in the pool yet: the first run passes, so a natural setup does not refuse everything.
    assert guard(home, "git push", ours)[0] == 0
    keep_report(home, [item("gamma-lib", 1)])
    code, _o, err = guard(home, "git push", ours)
    assert code == 2 and "no pool is left" in err and "first run" in err
    # Someone else's repository, or one whose owner can't be told, is not billed to the account's pool.
    theirs = repo(home, "delta-svc")
    git(theirs, "remote", "add", "origin", "https://example.invalid/other-owner/delta-svc.git")
    keep_report(home, [item("gamma-lib", 1), item("delta-svc", 50)])
    assert guard(home, "git push", theirs)[0] == 0
    assert guard(home, "git push", repo(home, "epsilon-kit"))[0] == 0
    assert CB.check("epsilon-kit", fetch=False)["state"] == "off"
    # ... while a named share still holds when the owner is unknown, and another owner's same name is not it.
    keep_report(home, [item("alpha-app", 60)])
    assert CB.check("alpha-app", fetch=False)["state"] == "over"
    assert CB.check("other-owner/alpha-app", fetch=False)["state"] == "off"
    assert guard(home, "git push", repo(home, "alpha-app"))[0] == 2


def test_a_stale_report_keeps_only_what_was_already_over(home):
    from interjector import health as HL
    profile(home)
    old = time.time() - CB.STALE_S - 60
    keep_report(home, [item("alpha-app", 100), item("beta-tool", 1)], fetched=old, error="HTTP 403")
    rep = CB.report()
    rows = {r["project"]: r for r in rep["rows"]}
    assert rep["stale"] and rows["alpha-app"]["state"] == "over" and rows["beta-tool"]["state"] == "unknown"
    assert CB.check("beta-tool", fetch=False)["state"] == "unknown"
    assert CB.check("alpha-app", fetch=False)["state"] == "over"
    kinds = {f["kind"]: f for f in HL.ci_findings(rep)}
    assert "ci-usage-stale" in kinds and "HTTP 403" in kinds["ci-usage-stale"]["text"]
    assert HL.SEVERITY["ci-usage-stale"] == "alert"
    assert any("stale" in line for line in CB.lines(rep))


def test_a_new_month_never_keeps_last_months_refusal(home):
    profile(home)
    last_month = time.time() - 40 * 86400
    keep_report(home, [item("alpha-app", 500)], now=last_month)
    assert CB.check("alpha-app", fetch=False)["state"] == "unknown"
    assert guard(home, "git push", repo(home, "alpha-app"))[0] == 0


def test_a_script_run_by_name_counts_as_a_write_and_a_message_does_not(home):
    profile(home)
    for cmd, tool in (("./set.py personal.toml ci_runner_projects=x", "Bash"),
                      (".\\set.py personal.toml ci_runner_projects", "PowerShell"),
                      ("./set.sh personal.toml ci_runner_projects", "Bash")):
        assert guard(home, cmd, home["tmp"], tool=tool)[0] == 2, cmd
    for cmd in ('git commit -m "fix code that reads personal.toml"', "grep -n x tools/set.py personal.toml"):
        assert guard(home, cmd, home["tmp"])[0] == 0, cmd


# ---- review round 5 -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    r'git commit -m "fix \"x\" quoting" && git push origin main',
    r'echo "say \"hi\""; git push origin main',
    r'git commit -am "it' + "'" + r's \"done\"" && git push',
    r'echo "a \" b" && gh workflow run ci.yml',
    r"printf '%s\n' " + r'"x\"y" ; gh pr create --fill',
    r"echo $'don\'t'; git push origin main",
    "git commit -m \"$(cat <<'EOF'\nFix 12\" screens\nEOF\n)\" && git push origin main",
    'echo "never closed; git push origin main',            # a quote that never closes: the rest is still read
])
def test_escaped_or_unbalanced_quotes_do_not_hide_a_later_push(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 2, cmd


@pytest.mark.parametrize("cmd", [
    'x="$(git push)"', 'out="$(git push origin main 2>&1)"; echo "$out"', 'local r="$(gh pr merge 5 --squash)"',
    'RUN="$(gh workflow run ci.yml)"',
])
def test_a_substitution_inside_an_assignment_is_read(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 2, cmd


def test_line_continuations_do_not_hide_the_command(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    over, fine = repo(home, "alpha-app"), repo(home, "beta-tool")
    git(fine, "remote", "add", "upstream", "https://example.invalid/%s/alpha-app.git" % ACCOUNT)
    api = ("gh api \\\n  --method POST \\\n  -H \"Accept: application/vnd.github+json\" \\\n"
           "  /repos/%s/alpha-app/actions/workflows/ci.yml/dispatches \\\n  -f \"ref=main\"" % ACCOUNT)
    for cmd in (api, "gh api --method POST \\\n /repos/%s/alpha-app/actions/runs/5/rerun" % ACCOUNT,
                "git push \\\n upstream main"):
        assert guard(home, cmd, fine)[0] == 2, cmd
    for cmd in ("gh workflow \\\n run ci.yml", "gh \\\n workflow run ci.yml", "git \\\n push origin main",
                "gh pr \\\n merge 5", "gh api \\\n -X POST repos/%s/alpha-app/dispatches" % ACCOUNT):
        assert guard(home, cmd, over)[0] == 2, cmd
    for cmd in ("gh workflow `\n run ci.yml", "git `\n push origin main"):
        assert guard(home, cmd, over, tool="PowerShell")[0] == 2, cmd


@pytest.mark.parametrize("cmd,tool", [
    ("git -c alias.p='!git push' p", "Bash"), ("git -c alias.p='push' p origin main", "Bash"),
    ('git -c alias.p="push origin" p main', "Bash"), ("cmd /c " * 6 + "git push", "Bash"),
    ('eval "git push origin main"', "Bash"), ("eval git push origin main", "Bash"),
    ("watch -n 60 git push", "Bash"), ("flock /tmp/l git push", "Bash"),
    ("Invoke-Command -ScriptBlock { git push origin main }", "PowerShell"),
    ("gh api https://api.github.com/repos/%s/alpha-app/dispatches -X POST" % ACCOUNT, "Bash"),
    ("gh api -X POST repos/%s/alpha-app/pulls -f head=x -f base=main" % ACCOUNT, "Bash"),
    ("gh api -X POST repos/%s/alpha-app/releases -f tag_name=v1" % ACCOUNT, "Bash"),
    ("gh api -X POST repos/%s/alpha-app/check-suites/9/rerequest" % ACCOUNT, "Bash"),
    ("gh api -X PUT repos/%s/alpha-app/contents/README.md -f message=m" % ACCOUNT, "Bash"),
    ("gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'", "Bash"),
    ("gh repo sync %s/alpha-app" % ACCOUNT, "Bash"), ("gh release edit v1 --draft=false", "Bash"),
])
def test_other_launches_and_api_routes_are_judged(home, cmd, tool):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"), tool=tool)[0] == 2, cmd


def test_the_push_url_decides_the_target(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    fine = repo(home, "beta-tool", origin="beta-tool")
    git(fine, "remote", "set-url", "--push", "origin", "https://example.invalid/%s/alpha-app.git" % ACCOUNT)
    assert guard(home, "git push origin main", fine)[0] == 2


@pytest.mark.parametrize("cmd", [
    "uv run set.py personal.toml ci_runner_projects", "uv run tools/set.py personal.toml ci_runner_projects=x",
    "pipx run edit.py personal.toml ci_runner_projects", "start set.py personal.toml ci_runner_projects",
    "Start-Process set.py personal.toml ci_runner_projects", "my-code personal.toml ci_runner_projects",
])
def test_settings_writes_refused_at_the_base_stay_refused(home, cmd):
    profile(home)
    assert guard(home, cmd, home["tmp"])[0] == 2, cmd


def test_a_line_the_reader_fails_on_is_judged_on_its_raw_text(home, monkeypatch, tmp_path, capsys):
    import ci_guard as CG

    def broken(*_a, **_k):
        raise ValueError("synthetic reader failure")
    seen = []
    monkeypatch.setattr(CG, "spend_commands", broken)
    monkeypatch.setattr(CG, "share_check", lambda rule, *a, **k: seen.append(rule) or {"state": "over", "text": "x"})
    payload = {"cwd": str(tmp_path)}
    assert CG._share_gate(payload, "odd ( line && git push origin main", "s") == 2
    assert CG._share_gate(payload, 'weird "x && gh workflow run ci.yml', "s") == 2
    assert seen == ["push", "trigger"]
    assert CG._share_gate(payload, "ls -la && echo git is fine", "s") == 0


# ---- review round 6 -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "git commit -m \"$(cat <<'EOF'\nRetry the upload\n\nIf git push fails on a 502, retry once.\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nDocs\n\ngh pr merge 5 --squash is now the documented way\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nLog\n\nTime git push takes is logged\nThen git push origin main runs again\nEOF\n)\"",
    "git commit -F - <<'EOF'\nFix the retry\n\ngit push now retries on a 502\nEOF",
    "gh issue comment 5 --body \"$(cat <<'EOF'\nThen gh pr merge 5 once green\nEOF\n)\"",
    "gh pr comment 5 --body-file - <<'EOF'\ngit push origin main went through\nEOF",
    "cat > docs/RUN.md <<'EOF'\nTo release:\ngh workflow run release.yml\ngh pr merge 5 --squash\nEOF",
    "tee notes.md <<EOF\ngit push origin main\nEOF",
    "cat <<-EOF > notes.md\n\tgit push origin main\n\tEOF",
    # reads that name the widened routes start nothing
    "gh api repos/%s/alpha-app/pulls" % ACCOUNT, "gh api repos/%s/alpha-app/releases" % ACCOUNT,
    "gh api repos/%s/alpha-app/contents/README.md" % ACCOUNT,
    "gh api graphql -f query='query { repository(owner: \"o\", name: \"r\") { pullRequests(first: 1) "
    "{ nodes { mergeable } } } }'",
    "bash -c 'bash -c \"cmd /c cmd /c cmd /c echo deep\"'",
])
def test_heredoc_bodies_and_reads_start_nothing(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 0, cmd


@pytest.mark.parametrize("cmd", [
    "git commit -m \"$(cat <<'EOF'\nRetry\nEOF\n)\" && git push origin main",
    "cat > notes.md <<'EOF'\ntext\nEOF\ngit push origin main",
    "bash <<'EOF'\ngit push origin main\nEOF",                 # a body fed to a shell runs
    "cat <<'EOF'\nnever closed\ngit push origin main",          # no closing line: nothing is skipped
])
def test_what_follows_or_runs_a_heredoc_is_still_judged(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 2, cmd


# ---- review round 7 -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    # a `<<WORD` that is not a heredoc (in quotes, a comment, arithmetic) blanks nothing after it
    "git commit -m \"ci_guard: blank <<EOF bodies\"\ngit push -u origin fix\n"
    "gh pr create --title t --body-file - <<'EOF'\nSummary\nEOF",
    "git commit -m 'note: <<EOF in a comment'\ngh pr create --fill\ncat > n.md <<EOF\nx\nEOF",
    "# write the notes with <<EOF below\ngit push origin main\ncat > n.md <<EOF\nx\nEOF",
    "echo \"use <<EOF\"\ngit push origin main\nEOF",
    "echo 'use <<EOF'\ngit push origin main\nEOF",
    "echo $((x<<y))\ngit push origin main\ny",
    "echo $((1 << n))\ngit push origin main\nn",
    # a body fed to a shell runs, whatever stands between the shell and the heredoc
    "bash > log.txt <<'EOF'\ngit push origin main\nEOF", "bash 2>&1 <<'EOF'\ngit push origin main\nEOF",
    "bash -o pipefail <<'EOF'\ngit push origin main\nEOF", "bash -s -- main <<'EOF'\ngit push origin main\nEOF",
    "\"C:/Program Files/Git/bin/bash.exe\" <<'EOF'\ngit push origin main\nEOF",
    "ssh host 'bash -s' <<'EOF'\ngit push origin main\nEOF", "ssh host <<'EOF'\ngit push origin main\nEOF",
    "sudo -s <<'EOF'\ngit push origin main\nEOF", "cat <<'EOF' | sh\ngit push origin main\nEOF",
    "bash <<A; cat > f <<B\ngit push origin main\nA\nx\nB",
])
def test_only_a_real_heredoc_body_is_skipped(home, cmd):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    assert guard(home, cmd, repo(home, "alpha-app"))[0] == 2, cmd


def test_a_backslash_quoted_delimiter_is_a_heredoc(home):
    profile(home)
    keep_report(home, [item("alpha-app", 100)])
    root = repo(home, "alpha-app")
    assert guard(home, "cat > f.md <<\\EOF\ngit push origin main\nEOF", root)[0] == 0
    assert guard(home, "cat > f.md <<E\"O\"F\ngit push origin main\nEOF", root)[0] == 0


def test_heredoc_reading_is_linear():
    import ci_guard as CG
    for text in ("cat <<X " * 2000 + "\n" + "x\n" * 10, "cat <<X\n" * 20000, "(" * 50000 + "cat <<X " * 2000):
        t = time.time()
        CG._drop_heredoc_bodies(text)
        assert time.time() - t < bound(2.0)


def test_interjector_copy_is_identical():
    a = (HOOKS / "gk_cibudget.py").read_bytes()
    b = (IJ / "hooks" / "gk_cibudget.py").read_bytes()
    assert a == b, "plugins/interjector/hooks/gk_cibudget.py must be a byte-identical copy of core's"
