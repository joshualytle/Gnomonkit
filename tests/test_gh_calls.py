"""The GitHub call record, the shared read cache and the spent-budget handling of the pace (hooks/gk_ghpace.py),
the shell hook that records a session's own gh commands (hooks/gh_record.py) and `gnomonkit github usage`.

Synthetic only: a made-up GNOMONKIT_HOME per test, fake runners and clocks, made-up owner/repo names.
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (str(CORE), str(CORE / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_ghpace as P  # noqa: E402
import gh_record as H  # noqa: E402
from gnomonkit_cmds import github as G  # noqa: E402

PRIMARY = "GraphQL: API rate limit already exceeded for user ID 1."
SECONDARY = "HTTP 403: You have exceeded a secondary rate limit."
TEXT = {"text": True, "capture_output": True}


@pytest.fixture
def pace(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "on")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PER_MINUTE", "600")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_BURST", "50")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "100")
    monkeypatch.delenv("GNOMONKIT_GH_CACHE_SECONDS", raising=False)
    monkeypatch.delenv("GNOMONKIT_GH_CALLER", raising=False)
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ROLE", raising=False)
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE", raising=False)
    monkeypatch.setattr(P, "_probe_limits", lambda cmd, kw: None)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "gk"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def runner(answers):
    calls = []

    def run(cmd, **kw):
        calls.append(list(cmd))
        rc, out, err = answers.pop(0) if answers else (0, "answer %d" % len(calls), "")
        return subprocess.CompletedProcess(cmd, rc, out, err)
    run.calls = calls
    return run


def go(cmd, run, clock, **kw):
    kw = dict(TEXT, **kw)
    kw.setdefault("cache", True)
    return P.run(cmd, runner=run, clock=clock, sleep=clock.sleep, say=lambda s: None, **kw)


def log(home):
    p = home / "gh-calls.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


# ---- what a call is ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd,fam,read", [
    (["gh", "pr", "view", "5", "--json", "state"], "graphql", True),
    (["gh", "issue", "list", "--repo", "o/r"], "graphql", True),
    (["gh", "issue", "comment", "1", "--body-file", "x"], "graphql", False),
    (["gh", "pr", "merge", "5", "--rebase"], "graphql", False),
    (["gh", "api", "repos/o/r/pulls?state=open"], "rest", True),
    (["gh", "api", "-X", "PATCH", "repos/o/r/issues/1", "-f", "state=closed"], "rest", False),
    (["gh", "api", "repos/o/r/issues/1/comments", "-f", "body=x"], "rest", False),
    (["gh", "api", "--method=GET", "repos/o/r/issues", "-f", "labels=x"], "rest", True),
    (["gh", "api", "graphql", "-f", "query=query { viewer { login } }"], "graphql", True),
    (["gh", "api", "graphql", "-f", "query=mutation { addComment }"], "graphql", False),
    (["gh", "api", "search/issues?q=x"], "search", True),
    (["gh", "api", "rate_limit"], "free", True),
    (["gh", "run", "list"], "rest", True),
    (["gh", "auth", "status"], "free", False),
])
def test_family_and_read(cmd, fam, read):
    assert P.family(cmd) == fam and P.is_read(cmd) is read


def test_describe_keeps_no_free_text():
    assert P.describe(["gh", "issue", "create", "--title", "secret title", "--body", "b"]) == "issue create"
    assert P.describe(["gh", "api", "repos/o/r/pulls?head=o:branch"]) == "api GET repos/o/r/pulls"


@pytest.mark.parametrize("text,kind", [(PRIMARY, "primary"), ("API rate limit exceeded for 1.2.3.4", "primary"),
                                       (SECONDARY, "secondary"), ("HTTP 429: Too Many Requests", "secondary"),
                                       ("was submitted too quickly", "secondary"), ("HTTP 404: Not Found", None)])
def test_limit_kind(text, kind):
    assert P.limit_kind(text) == kind


# ---- the shared read cache -----------------------------------------------------------------------------------
def test_an_identical_read_is_answered_from_the_cache_until_it_expires(pace):
    clock, run = Clock(), runner([])
    cmd = ["gh", "pr", "list", "--json", "number"]
    first = go(cmd, run, clock)
    clock.t += 30
    second = go(cmd, run, clock)
    assert len(run.calls) == 1 and second.stdout == first.stdout and second.returncode == 0
    clock.t += P.DEFAULTS["read_cache_seconds"]
    go(cmd, run, clock)
    assert len(run.calls) == 2
    assert [e["out"] for e in log(pace)] == ["ok", "cached", "ok"]


def test_a_read_in_another_folder_is_not_the_same_read(pace, tmp_path):
    clock, run = Clock(), runner([])
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    go(["gh", "pr", "list"], run, clock, cwd=str(tmp_path / "a"))
    go(["gh", "pr", "list"], run, clock, cwd=str(tmp_path / "b"))
    assert len(run.calls) == 2


def test_a_write_empties_the_cache(pace):
    clock, run = Clock(), runner([])
    read = ["gh", "issue", "view", "7", "--repo", "o/r"]
    go(read, run, clock)
    go(["gh", "issue", "edit", "7", "--repo", "o/r", "--add-label", "x"], run, clock)
    go(read, run, clock)
    assert len(run.calls) == 3


def test_a_failed_read_is_not_cached_and_a_merge_always_asks(pace):
    clock, run = Clock(), runner([(1, "", "HTTP 502"), (0, "a", ""), (0, "b", "")])
    cmd = ["gh", "pr", "view", "5"]
    assert go(cmd, run, clock).returncode == 1
    go(cmd, run, clock)
    r = go(cmd, run, clock, priority=True)
    assert len(run.calls) == 3 and r.stdout == "b"


def test_a_read_a_decision_rests_on_always_asks_but_refreshes_the_cache(pace):
    clock, run = Clock(), runner([(0, "old", ""), (0, "new", "")])
    cmd = ["gh", "pr", "list", "--base", "main"]
    go(cmd, run, clock)
    assert go(cmd, run, clock, cache=False).stdout == "new"          # no cache asked for: GitHub answers
    assert go(cmd, run, clock).stdout == "new" and len(run.calls) == 2  # and the fresh answer is the cached one


def test_a_read_on_its_way_while_a_write_goes_out_is_not_cached(pace):
    clock = Clock()
    cmd = ["gh", "pr", "list"]
    go(cmd, runner([]), clock)                                        # a cache folder exists

    def slow(c, **kw):                                                # another session writes during this read
        P.cache_clear()
        return subprocess.CompletedProcess(c, 0, "before the write", "")
    go(cmd, slow, clock, cache=False)                                 # a fresh read, so it runs
    run = runner([])
    go(cmd, run, clock)
    assert len(run.calls) == 1                                        # the pre-write answer was not kept


def test_an_answer_whose_file_survived_a_write_is_not_served(pace, monkeypatch):
    clock, run = Clock(), runner([])
    cmd = ["gh", "pr", "list"]
    go(cmd, run, clock)
    with monkeypatch.context() as m:                                  # a reader holds every file open
        m.setattr(P.os, "unlink", lambda p: (_ for _ in ()).throw(PermissionError(p)))
        P.cache_clear()
    assert list((pace / "gh-cache").glob("*.json"))                   # the answer's file is still there
    go(cmd, run, clock)
    assert len(run.calls) == 2


def test_with_the_cache_off_nothing_is_written(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_CACHE_SECONDS", "0")
    go(["gh", "issue", "list"], runner([]), Clock())
    assert not list((pace / "gh-cache").glob("*.json")) if (pace / "gh-cache").exists() else True


def test_a_query_from_a_file_counts_as_a_write():
    assert not P.is_read(["gh", "api", "graphql", "-F", "query=@q.graphql"])
    assert not P.is_read(["gh", "api", "graphql", "--input", "body.json"])
    assert P.is_read(["gh", "api", "graphql", "-f", "query=query { viewer { login } }"])


def test_another_login_is_another_read(pace, monkeypatch):
    clock, run = Clock(), runner([])
    go(["gh", "pr", "list"], run, clock, env={"GH_TOKEN": "synthetic-one"})
    go(["gh", "pr", "list"], run, clock, env={"GH_TOKEN": "synthetic-two"})
    assert len(run.calls) == 2


def test_watch_loops_and_bytes_are_never_cached(pace):
    clock, run = Clock(), runner([])
    for _ in range(2):
        go(["gh", "pr", "checks", "5", "--watch"], run, clock)
        P.run(["gh", "pr", "view", "5"], runner=run, clock=clock, sleep=clock.sleep, say=lambda s: None)
    assert len(run.calls) == 4


def test_the_cache_can_be_turned_off(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_CACHE_SECONDS", "0")
    clock, run = Clock(), runner([])
    go(["gh", "pr", "list"], run, clock)
    go(["gh", "pr", "list"], run, clock)
    assert len(run.calls) == 2


# ---- a spent hourly budget -----------------------------------------------------------------------------------
def spent_graphql(now):
    return {"core": {"remaining": 4000, "reset": now + 900}, "graphql": {"remaining": 0, "reset": now + 1200},
            "search": {"remaining": 30, "reset": now + 60}}


def test_a_spent_budget_is_not_retried_and_holds_that_family_only(pace, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(P, "_probe_limits", lambda cmd, kw: spent_graphql(clock()))
    run = runner([(1, "", PRIMARY)])
    r = go(["gh", "pr", "view", "5"], run, clock)
    assert r.returncode == 1 and len(run.calls) == 1            # not retried: retrying cannot help
    state = json.loads((pace / "gh-pace.json").read_text(encoding="utf-8"))
    assert state["spent"]["graphql"] == clock() + 1200 and not state.get("strikes")
    later = go(["gh", "issue", "list"], run, clock)               # another GraphQL call: refused without a call
    assert len(run.calls) == 1 and later.returncode == 1
    assert "used up until" in later.stderr and "do not retry it in a loop" in later.stderr
    assert P.rate_limited(later.stderr)                           # callers still see a rate-limit refusal
    go(["gh", "api", "repos/o/r/pulls"], run, clock)              # REST still goes
    assert len(run.calls) == 2
    clock.t += 1201
    go(["gh", "issue", "list"], run, clock)                       # after the reset GraphQL goes again
    assert len(run.calls) == 3
    assert [e["out"] for e in log(pace)] == ["primary", "refused", "ok", "ok"]


def test_a_short_wait_for_the_reset_is_waited(pace, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(P, "_probe_limits", lambda cmd, kw: {"graphql": {"remaining": 0, "reset": clock() + 40}})
    run = runner([(1, "", PRIMARY)])
    go(["gh", "pr", "view", "5"], run, clock)
    start = clock()
    r = go(["gh", "pr", "view", "6"], run, clock)
    assert r.returncode == 0 and clock() >= start + 40 and len(run.calls) == 2


def test_a_primary_message_with_nothing_spent_is_treated_as_a_burst(pace, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(P, "_probe_limits", lambda cmd, kw: {"graphql": {"remaining": 10, "reset": clock() + 60}})
    run = runner([(1, "", PRIMARY), (0, "ok", "")])
    r = go(["gh", "pr", "view", "5"], run, clock)
    assert r.returncode == 0 and len(run.calls) == 2
    assert [e["out"] for e in log(pace)] == ["secondary", "ok"]


def test_a_secondary_limit_is_recorded_as_such(pace):
    clock, run = Clock(), runner([(1, "", SECONDARY), (0, "ok", "")])
    go(["gh", "issue", "comment", "1"], run, clock)
    assert [e["out"] for e in log(pace)] == ["secondary", "ok"]


# ---- the record ----------------------------------------------------------------------------------------------
def test_the_record_names_the_pass_and_the_role(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_CALLER", "dispatch poll")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROLE", "sub")
    go(["gh", "issue", "create", "--title", "private words"], runner([]), Clock())
    e = log(pace)[0]
    assert e["via"] == "dispatch poll" and e["role"] == "sub" and e["gh"] == "issue create"
    assert "private" not in json.dumps(e)


def test_no_record_with_the_pace_off(pace, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "off")
    P.record(["gh", "pr", "view"], "shell")
    assert log(pace) == []


def test_the_record_rolls_over(pace, monkeypatch):
    P.record(["gh", "pr", "view"], "shell")
    line = (pace / "gh-calls.jsonl").stat().st_size
    monkeypatch.setattr(P, "LOG_MAX_BYTES", int(line * 5.5))          # rolls over once in ten lines
    for _ in range(9):
        P.record(["gh", "pr", "view"], "shell")
    assert (pace / "gh-calls.jsonl.1").exists() and len(P.read_log()) == 10


# ---- the shell hook ------------------------------------------------------------------------------------------
def test_the_hook_finds_gh_by_a_windows_path():
    assert H.gh_commands('"C:\\Tools\\GitHub CLI\\gh.exe" pr view 3') == [["gh", "pr", "view", "3"]]


def test_the_hook_finds_gh_commands_in_a_shell_line():
    line = 'cd x && GH_DEBUG=api gh pr checks 12 --watch | tail -3; "C:/Tools/gh.exe" api repos/o/r; echo high'
    assert H.gh_commands(line) == [["gh", "pr", "checks", "12", "--watch"], ["gh", "api", "repos/o/r"]]
    assert H.gh_commands("git push && echo light") == []


def test_the_hook_records_and_never_refuses(pace, monkeypatch):
    payload = {"tool_name": "Bash", "tool_input": {"command": "gh pr checks 3 --watch && gh pr view 3"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert H.main() == 0
    got = log(pace)
    assert [e["gh"] for e in got] == ["pr checks", "pr view"] and all(e["out"] == "shell" for e in got)
    assert got[0].get("watch") is True and "watch" not in got[1]


def test_the_hook_is_dispatched_for_shells():
    import dispatch as HD
    assert ("gh_record", HD.SHELLS) in HD.HOOKS["PreToolUse"]


# ---- gnomonkit github usage ----------------------------------------------------------------------------------
def test_usage_counts_callers_families_and_repeats(pace, monkeypatch):
    clock = Clock()
    monkeypatch.setenv("GNOMONKIT_GH_CALLER", "dispatch poll")
    run = runner([])
    go(["gh", "issue", "list", "--repo", "o/r"], run, clock)
    clock.t += 120                                         # past the cache, inside the repeat window
    go(["gh", "issue", "list", "--repo", "o/r"], run, clock)
    go(["gh", "issue", "list", "--repo", "o/r"], run, clock)   # cached
    monkeypatch.delenv("GNOMONKIT_GH_CALLER")
    go(["gh", "api", "repos/o/r/pulls"], run, clock)
    P.record(["gh", "pr", "checks", "1", "--watch"], "shell", watch=True, clock=clock)
    s = G.summarise(P.read_log(0), 1.0, clock())
    assert s["calls"] == 5 and s["reached_github"] == 4 and s["outcomes"]["cached"] == 1
    assert s["families_reaching_github"] == {"graphql": 3, "rest": 1}
    assert s["repeated_reads_within_5_min"] == 2 and s["watch_loops"] == 1
    callers = dict(s["callers"])
    assert sum(n for c, n in callers.items() if c.startswith("dispatch poll")) == 2
    assert callers["session shell"] == 1
    out = G.text(s)
    assert "about 4.0 an hour" in out and "Refusals" not in out and "1 answered from the shared cache" in out


def test_usage_with_an_empty_record(pace):
    assert "Nothing is recorded yet" in G.text(G.summarise([], 24.0))


# ---- the reads the tick's passes make (interjector) -----------------------------------------------------------
IJ = ROOT / "plugins" / "interjector"


@pytest.fixture
def roles(pace, monkeypatch):
    for p in (str(IJ), str(IJ / "hooks")):
        if p not in sys.path:
            sys.path.insert(0, p)
    from interjector import roles as R
    calls = []

    def fake_run(cmd, runner=None, max_wait=None, priority=False, cache=False, **kw):
        calls.append((list(cmd[1:]), cache))
        args = list(cmd[1:])
        if args[:2] == ["pr", "view"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"state": R.states.pop(0), "url": R.url}), "")
        return subprocess.CompletedProcess(cmd, 0, "[]", "")
    R.states = []
    R.url = None
    monkeypatch.delenv("GH_REPO", raising=False)
    monkeypatch.delenv("GH_HOST", raising=False)
    monkeypatch.setattr(sys.modules["gk_ghpace"], "run", fake_run)
    monkeypatch.setenv("GNOMONKIT_GH_CMD", json.dumps(["gh"]))
    R.calls = calls
    return R


REMOTE_A = "https://github.example/example-org/alpha.git"
REMOTE_B = "github.example:example-org/beta.git"     # the scp-like form
PR_A = "https://github.example/example-org/alpha/pull/%d"
PR_B = "https://github.example/example-org/beta/pull/%d"


def _repo(folder, **remotes):
    """A made-up local repository with the given remotes (name=url); nothing is fetched."""
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True, **TEXT)
    for name, url in remotes.items():
        subprocess.run(["git", "-C", str(folder), "remote", "add", name, url], check=True, **TEXT)
    return str(folder)


def _seed(roles, entries):
    roles._final_path().parent.mkdir(parents=True, exist_ok=True)
    roles._final_path().write_text(json.dumps({k: {"state": "MERGED", "at": 1.0} for k in entries}),
                                   encoding="utf-8")


def test_a_merged_pull_request_is_asked_once(roles, tmp_path):
    d = _repo(tmp_path / "w", origin=REMOTE_A)
    roles.states += ["MERGED"]
    roles.url = PR_A % 12
    assert roles.pr_state("12", cwd=d) == ("MERGED", None)
    assert roles.pr_state("12", cwd=d) == ("MERGED", None)
    assert len(roles.calls) == 1 and roles.calls[0][1] is False     # through the pace, never from the read cache
    assert list(json.loads(roles._final_path().read_text(encoding="utf-8"))) == [PR_A % 12]


def test_the_same_folder_and_number_on_another_remote_is_asked_again(roles, tmp_path):
    d = _repo(tmp_path / "w", origin=REMOTE_A)
    roles.states += ["MERGED", "OPEN"]
    roles.url = PR_A % 17
    assert roles.pr_state("17", cwd=d)[0] == "MERGED"
    subprocess.run(["git", "-C", d, "remote", "set-url", "origin", REMOTE_B], check=True, **TEXT)
    roles.url = PR_B % 17
    assert roles.pr_state("17", cwd=d) == ("OPEN", None) and len(roles.calls) == 2


def test_a_missing_folder_is_never_asked_or_remembered(roles, tmp_path, monkeypatch):
    monkeypatch.chdir(_repo(tmp_path / "elsewhere", origin=REMOTE_A))   # where gh would fall back to running
    gone = str(tmp_path / "removed-worktree")
    roles.states += ["MERGED"]
    roles.url = PR_A % 17                                       # that folder's repository's #17 is merged
    state, why = roles.pr_state("17", cwd=gone)
    assert state is None and "gone" in why                       # unknown keeps the session
    assert roles.calls == [] and not roles._final_path().exists()


def test_a_url_and_a_bare_number_share_one_entry(roles, tmp_path):
    d = _repo(tmp_path / "w", origin=REMOTE_A)
    roles.states += ["MERGED", "MERGED"]
    roles.url = PR_A % 12
    assert roles.pr_state("12", cwd=d)[0] == "MERGED"
    assert roles.pr_state(PR_A % 12)[0] == "MERGED"
    assert roles.pr_state("https://github.example/Example-Org/Alpha/pull/12")[0] == "MERGED"
    assert len(roles.calls) == 1
    roles.url = PR_A % 31
    assert roles.pr_state(PR_A % 31)[0] == "MERGED"
    assert roles.pr_state("31", cwd=d)[0] == "MERGED" and len(roles.calls) == 2


@pytest.mark.parametrize("remotes", [{}, {"origin": REMOTE_A, "upstream": REMOTE_B}, {"origin": "/srv/not-a-host"}])
def test_an_unresolvable_repository_does_not_touch_the_memo(roles, tmp_path, remotes):
    d = _repo(tmp_path / "w", **remotes)
    _seed(roles, [PR_A % 12, PR_B % 12])
    before = roles._final_path().read_text(encoding="utf-8")
    roles.states += ["OPEN", "MERGED"]
    roles.url = PR_A % 12
    assert roles.pr_state("12", cwd=d)[0] == "OPEN"
    assert roles.pr_state("12", cwd=d)[0] == "MERGED" and len(roles.calls) == 2
    assert roles._final_path().read_text(encoding="utf-8") == before


def test_the_set_default_remote_decides_and_gh_repo_overrides(roles, tmp_path, monkeypatch):
    d = _repo(tmp_path / "w", origin=REMOTE_B, upstream=REMOTE_A)
    subprocess.run(["git", "-C", d, "config", "remote.upstream.gh-resolved", "base"], check=True, **TEXT)
    assert roles._final_key("12", d) == PR_A % 12
    monkeypatch.setenv("GH_REPO", "github.example/example-org/beta")
    assert roles._final_key("12", d) == PR_B % 12


def test_an_answer_for_another_repository_is_not_remembered(roles, tmp_path):
    d = _repo(tmp_path / "w", origin=REMOTE_A)
    roles.states += ["MERGED", "OPEN"]
    roles.url = PR_B % 12                                       # gh resolved the number to another repository
    state, why = roles.pr_state("12", cwd=d)
    assert state is None and "beta" in why                       # not this pull request's state: unknown
    assert not roles._final_path().exists()


def test_an_ssh_alias_host_is_the_same_repository(roles, tmp_path):
    d = _repo(tmp_path / "w", origin="second-account:example-org/alpha.git")   # an ssh host alias
    roles.states += ["OPEN"]
    roles.url = PR_A % 12                                       # GitHub's url names its own host, not the alias
    assert roles.pr_state("12", cwd=d) == ("OPEN", None)


def test_a_merged_entry_expires(roles, tmp_path):
    d = _repo(tmp_path / "w", origin=REMOTE_A)
    roles._final_path().parent.mkdir(parents=True, exist_ok=True)
    roles._final_path().write_text(json.dumps({PR_A % 3: {"state": "MERGED",
                                                          "at": time.time() - roles.FINAL_KEEP_S - 60}}),
                                   encoding="utf-8")
    roles.states += ["OPEN"]                                    # the name was reused: a new repository's #3
    roles.url = PR_A % 3
    assert roles.pr_state("3", cwd=d) == ("OPEN", None) and len(roles.calls) == 1


def test_an_entry_keyed_by_folder_is_ignored_and_dropped(roles, tmp_path):
    d = _repo(tmp_path / "w", origin=REMOTE_A)
    _seed(roles, [d + "#12"])
    roles.states += ["OPEN", "MERGED"]
    roles.url = PR_A % 12
    assert roles.pr_state("12", cwd=d)[0] == "OPEN"
    assert roles.pr_state("12", cwd=d)[0] == "MERGED"
    assert list(json.loads(roles._final_path().read_text(encoding="utf-8"))) == [PR_A % 12]


def test_an_open_pull_request_is_asked_every_time(roles, tmp_path):
    roles.states += ["OPEN", "MERGED"]
    assert roles.pr_state("13", cwd=str(tmp_path))[0] == "OPEN"
    assert roles.pr_state("13", cwd=str(tmp_path))[0] == "MERGED"
    assert len(roles.calls) == 2


def test_a_closed_pull_request_is_asked_every_time(roles, tmp_path):
    roles.states += ["CLOSED", "MERGED"]                              # reopened and merged since
    assert roles.pr_state("14", cwd=str(tmp_path))[0] == "CLOSED"
    assert roles.pr_state("14", cwd=str(tmp_path))[0] == "MERGED" and len(roles.calls) == 2


def test_open_pull_requests_before_a_branch_delete_are_always_asked(roles, tmp_path):
    assert roles.open_prs_on("main", cwd=str(tmp_path)) == (0, None)
    assert roles.open_prs_on("main", cwd=str(tmp_path)) == (0, None)
    assert [c for c in roles.calls] == [(["pr", "list", "--base", "main", "--state", "open", "--json", "number"],
                                         False)] * 2


def test_the_memo_is_off_with_the_pace(roles, tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "off")
    roles.states += ["MERGED", "MERGED"]
    roles.pr_state("15", cwd=str(tmp_path))
    roles.pr_state("15", cwd=str(tmp_path))
    assert len(roles.calls) == 2


def test_a_session_list_reuses_a_recent_whole_owner_queue(pace, monkeypatch):
    for p in (str(IJ), str(IJ / "hooks")):
        if p not in sys.path:
            sys.path.insert(0, p)
    from interjector import ownerq as OQ
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    calls = []

    def runner(cwd, *argv):
        calls.append(argv)
        return 0, json.dumps({"items": [{"ref": "example-org/a#1"}]}), ""
    where = {"/work/a": "example-org/a"}
    first = OQ.fetch(["/work/a"], runner=runner, repo_of=where.get)
    n = len(calls)
    again = OQ.fetch(["/work/a"], runner=runner, repo_of=where.get, max_age=180)
    assert again == first and len(calls) == n                        # reused, no lookup
    OQ.fetch(["/work/a"], runner=runner, repo_of=where.get)          # max_age 0 (the tick): always read
    assert len(calls) == 2 * n


def test_a_part_read_owner_queue_is_never_reused(pace, monkeypatch):
    for p in (str(IJ), str(IJ / "hooks")):
        if p not in sys.path:
            sys.path.insert(0, p)
    from interjector import ownerq as OQ
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    calls = []

    def runner(cwd, *argv):
        calls.append(argv)
        return 1, "", "GitHub rate limit"
    where = {"/work/a": "example-org/a"}
    OQ.fetch(["/work/a"], runner=runner, repo_of=where.get)
    n = len(calls)
    OQ.fetch(["/work/a"], runner=runner, repo_of=where.get, max_age=180)
    assert len(calls) == 2 * n


# ---- a named repository's visibility (core) ------------------------------------------------------------------
def test_a_named_repository_visibility_is_kept_on_disk(pace, monkeypatch):
    from gnomonkit_cmds import work as WK
    from gnomonkit_cmds import _work_source as W
    asked = []

    def gh_json(args, cwd=None, cache=False):
        asked.append(args)
        return {"nameWithOwner": "example-org/alpha", "visibility": "PRIVATE"}
    monkeypatch.setattr(W, "gh_json", gh_json)
    WK._VISIBILITY.clear()
    assert WK._view_repo("example-org/alpha") == ("example-org/alpha", "PRIVATE")
    WK._VISIBILITY.clear()                                            # a new process
    assert WK._view_repo("example-org/alpha") == ("example-org/alpha", "PRIVATE")
    assert len(asked) == 1


# ---- a session list with no GitHub call ----------------------------------------------------------------------
def _dispatch_module():
    import importlib.util
    for p in (str(IJ), str(IJ / "hooks")):
        if p not in sys.path:
            sys.path.insert(0, p)
    spec = importlib.util.spec_from_file_location("dispatch_gh_calls", IJ / "skills" / "session-dispatch" /
                                                  "dispatch.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_gh_calls"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("args", [["list", "--json", "--local", "--no-owner-queue"],
                                  ["list", "--local", "--no-owner-queue"]])
def test_list_with_no_owner_queue_starts_no_gh_process(pace, monkeypatch, capsys, args):
    D = _dispatch_module()
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    monkeypatch.setenv("GNOMONKIT_GH_CMD", json.dumps(["gh"]))
    entry = {"id": "ab12cd34", "sessionId": "ab12cd34-0000", "name": "demo:main", "kind": "background",
             "status": "idle", "state": "working", "cwd": str(pace), "pid": 4242}
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: ([entry], None))
    monkeypatch.setattr(D.BK, "extra_entries", lambda *a, **k: ([], None))
    started = []
    real_run, real_popen = subprocess.run, subprocess.Popen

    def watch(real):
        def call(cmd, *a, **k):
            words = [str(c) for c in (cmd if isinstance(cmd, (list, tuple)) else [cmd])]
            if any(Path(w).name.lower() in ("gh", "gh.exe") for w in words) or "gnomonkit.py" in " ".join(words):
                started.append(words)
                raise AssertionError("a GitHub call was started: %s" % words[:4])
            return real(cmd, *a, **k)
        return call
    monkeypatch.setattr(subprocess, "run", watch(real_run))
    monkeypatch.setattr(subprocess, "Popen", watch(real_popen))
    monkeypatch.setattr(D.OQ, "fetch", lambda *a, **k: started.append("owner queue") or {"owner": [], "work": []})
    monkeypatch.setattr(D, "stop_finished", lambda *a, **k: started.append("stop pass") or [])
    assert D.main(args) == 0
    assert started == []
    if "--json" in args:
        assert [r["name"] for r in json.loads(capsys.readouterr().out)] == ["demo:main"]


# ---- owner asks: a filing and a close read fresh -------------------------------------------------------------
def test_filing_and_closing_owner_asks_read_fresh(monkeypatch):
    from gnomonkit_cmds import _owner_queue as OQC
    from gnomonkit_cmds import _work_source as W
    seen = []
    monkeypatch.setattr(W, "gh_json", lambda args, cwd=None, cache=False: seen.append(cache) or [])
    OQC.owner_issues("example-org/notes")
    OQC.owner_issues("example-org/notes", fresh=True)
    OQC.queue(["example-org/notes"], fresh=True, settle=False)
    assert seen == [True, False, False]


# ---- shared files under concurrent writers, and the stop pass's short wait ---------------------------------
def _hammer(write, n=24):
    import threading
    P.LOCK_WAIT_S, saved = 60.0, P.LOCK_WAIT_S                    # a loaded machine: never fall open in the test
    threads = [threading.Thread(target=write, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    P.LOCK_WAIT_S = saved


def test_concurrent_pull_request_memo_writes_keep_every_entry(roles, tmp_path):
    _hammer(lambda i: roles._final_put(PR_A % i, "MERGED"))
    data = json.loads(roles._final_path().read_text(encoding="utf-8"))
    assert sorted(data) == sorted(PR_A % i for i in range(24))


def test_concurrent_owner_queue_cache_writes_keep_every_entry(pace):
    for p in (str(IJ), str(IJ / "hooks")):
        if p not in sys.path:
            sys.path.insert(0, p)
    from interjector import ownerq as OQ
    _hammer(lambda i: OQ._shared_put("set-%d" % i, {"owner": [], "work": [], "complete": True}))
    data = json.loads(OQ._shared_path().read_text(encoding="utf-8"))
    assert sorted(data) == sorted("set-%d" % i for i in range(24))


def test_concurrent_visibility_cache_writes_keep_every_entry(pace):
    from gnomonkit_cmds import work as WK
    _hammer(lambda i: WK._folder_cache_put(None, ("example-org/r%d" % i, "PRIVATE"), "repo:example-org/r%d" % i))
    data = json.loads(Path(WK._folder_cache_path()).read_text(encoding="utf-8"))
    assert sorted(data) == sorted("repo:example-org/r%d" % i for i in range(24))


def test_the_stop_pass_reads_wait_no_longer_than_gh_itself(pace, monkeypatch):
    for p in (str(IJ), str(IJ / "hooks")):
        if p not in sys.path:
            sys.path.insert(0, p)
    from interjector import roles as R
    waits = []

    def fake_run(cmd, runner=None, max_wait=None, priority=False, cache=False, **kw):
        waits.append(max_wait)
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"state": "OPEN"}) if "view" in cmd else "[]", "")
    monkeypatch.setattr(sys.modules["gk_ghpace"], "run", fake_run)
    monkeypatch.setenv("GNOMONKIT_GH_CMD", json.dumps(["gh"]))
    R.pr_state("21", cwd=str(pace.parent))   # a folder that exists
    R.open_prs_on("main", cwd=str(pace.parent))
    assert waits == [R.GH_TIMEOUT_S, R.GH_TIMEOUT_S]


def test_a_refused_state_read_keeps_the_session_and_says_why(roles, monkeypatch, tmp_path):
    def refused(cmd, runner=None, max_wait=None, priority=False, cache=False, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "gnomonkit: GitHub is rate-limiting this machine's calls")
    monkeypatch.setattr(sys.modules["gk_ghpace"], "run", refused)
    state, why = roles.pr_state("22", cwd=str(tmp_path))
    assert state is None and "rate-limiting" in why
