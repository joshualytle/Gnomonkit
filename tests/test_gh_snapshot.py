"""The repository snapshot (core's _gh_snapshot): one conditional REST read of a repository's open issues that the
work list, the owner list and the roadmap share, with the pace's changes under it (#907).

Synthetic data only: made-up repositories (example-org/...) in the fake gh (tests/fake_gh.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "core" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_gh  # noqa: E402
import gk_ghpace as P  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _gh_snapshot as S  # noqa: E402
from gnomonkit_cmds import _owner_queue as OQ  # noqa: E402
from gnomonkit_cmds import _roadmap as RM  # noqa: E402
from gnomonkit_cmds import _work_source as W  # noqa: E402
from gnomonkit_cmds import github as GH  # noqa: E402

REPO = "example-org/sample-notes"
OTHER = "example-org/other-notes"


@pytest.fixture
def gh(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_")):
            monkeypatch.delenv(k, raising=False)
    fake = fake_gh.install(tmp_path / "gh")
    monkeypatch.setenv("PATH", str(fake.bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_GH_DIR", str(fake.folder))
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_GH_PACE_PER_MINUTE", "6000")
    monkeypatch.setenv("GNOMONKIT_GH_PACE_BURST", "1000")
    monkeypatch.setattr(P, "_probe_limits", lambda cmd, kw: None)
    C._CACHE.clear()
    fake.repo(REPO)
    fake.repo(OTHER)
    fake.issue(REPO, 1, "First item", body="the first", labels=["gk:work", "gk:open"],
               comments=[{"body": "a note", "createdAt": "2026-01-02T00:00:00Z"}])
    fake.issue(REPO, 2, "An owner ask", body="please look", labels=["gk:owner"])
    fake.issue(REPO, 3, "Unlabelled", labels=[])
    fake.issue(REPO, 4, "Closed item", labels=["gk:work"], state="CLOSED")
    return fake


def reads(fake) -> list:
    return [c for c in fake.calls() if c.get("read")]


def test_three_views_share_one_read_per_repository(gh):
    work = W.list_issues(REPO)
    owner = OQ.owner_issues(REPO)
    opened = S.open_issues(REPO, W.WORK_LABEL)
    assert [i["number"] for i in work] == [1] == [i["number"] for i in opened]
    assert [i["number"] for i in owner] == [2]
    # one page of issues, one page of comments for the one issue that has any; nothing through GraphQL
    paths = [c["args"][4] for c in reads(gh)]
    assert paths == ["repos/%s/issues" % REPO, "repos/%s/issues/1/comments" % REPO]
    assert not [c for c in gh.calls() if c["args"][:2] == ["issue", "list"]]


def test_the_rows_have_the_shape_gh_gives(gh):
    item = W.list_issues(REPO)[0]
    assert item["state"] == "OPEN" and item["title"] == "First item" and item["body"] == "the first"
    assert item["url"] == "https://github.com/%s/issues/1" % REPO
    assert {x["name"] for x in item["labels"]} == {"gk:work", "gk:open"}
    c = item["comments"][0]
    assert c["body"] == "a note" and c["createdAt"] == "2026-01-02T00:00:00Z" and c["author"]["login"]
    assert W.state_of(item) == "open"


def test_a_young_snapshot_is_reused_without_any_call(gh):
    W.list_issues(REPO)
    n = len(gh.calls())
    OQ.owner_issues(REPO)
    W.list_issues(REPO)
    assert len(gh.calls()) == n


def test_an_expired_snapshot_is_read_again_conditionally_and_a_304_costs_nothing(gh, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_LIST_CACHE_SECONDS", "0")
    W.list_issues(REPO)
    before = len(reads(gh))
    got = W.list_issues(REPO)
    again = reads(gh)[before:]
    # the list page went with its ETag and GitHub answered 304; the unchanged issue's comments were not read
    assert len(again) == 1 and "-H" in again[0]["args"]
    assert [i["number"] for i in got] == [1] and got[0]["comments"][0]["body"] == "a note"
    outs = [e["out"] for e in P.read_log()]
    assert "unchanged" in outs


def test_a_write_to_the_repository_makes_the_next_read_ask(gh):
    W.list_issues(REPO)
    p = Path(gh.folder) / "c.md"
    p.write_text("claimed", encoding="utf-8")
    W.gh(["issue", "comment", "1", "--repo", REPO, "--body-file", str(p)])
    got = W.list_issues(REPO)
    assert [c["body"] for c in got[0]["comments"]] == ["a note", "claimed"]


def test_a_write_to_another_repository_leaves_the_snapshot(gh):
    W.list_issues(REPO)
    p = Path(gh.folder) / "c.md"
    p.write_text("elsewhere", encoding="utf-8")
    gh.issue(OTHER, 1, "x", labels=["gk:work"])
    W.gh(["issue", "comment", "1", "--repo", OTHER, "--body-file", str(p)])
    n = len(reads(gh))
    W.list_issues(REPO)
    assert len(reads(gh)) == n


def test_a_comment_in_the_same_second_is_read_although_updated_at_did_not_move(gh):
    # updated_at has one-second resolution: a comment added in the second of the last snapshot leaves it
    # unchanged, so only the listing's comment count shows it. Seeded directly, no clock involved.
    W.list_issues(REPO)
    d = gh.load()
    issue = d["repos"][REPO]["issues"]["1"]
    issue["comments"].append(fake_gh._comment(d, REPO, 1, "same second", issue["updatedAt"]))
    gh.save(d)
    got = W.list_issues(REPO, fresh=True)
    assert [c["body"] for c in got[0]["comments"]] == ["a note", "same second"]


def test_fresh_always_asks(gh):
    W.list_issues(REPO)
    n = len(reads(gh))
    W.list_issues(REPO, fresh=True)
    assert len(reads(gh)) == n + 1
    OQ.owner_issues(REPO, fresh=True)
    assert len(reads(gh)) == n + 2


def test_pull_requests_in_the_rest_list_are_left_out(gh):
    d = gh.load()
    d["repos"][REPO]["rest_pulls"] = [{"number": 9, "title": "a pull request", "state": "open",
                                      "labels": [{"name": "gk:work"}], "comments": 0}]
    gh.save(d)
    assert [i["number"] for i in W.list_issues(REPO)] == [1]


def test_pages_follow_the_link_without_an_ampersand_on_the_command_line(gh, monkeypatch):
    for n in range(10, 260):
        gh.issue(REPO, n, "bulk %d" % n, labels=["gk:work"])
    got = W.list_issues(REPO, limit=500)
    assert len(got) == 251
    for c in reads(gh):
        assert not any("&" in a for a in c["args"])
    assert sorted({x for c in reads(gh) for x in c["args"] if x.startswith("page=")}) == ["page=2", "page=3"]


def test_with_the_pace_off_lists_go_through_gh_as_before(gh, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "off")
    assert [i["number"] for i in W.list_issues(REPO)] == [1]
    assert not reads(gh)
    assert [c for c in gh.calls() if c["args"][:2] == ["issue", "list"]]


def test_a_cursor_read_is_never_the_snapshot(gh):
    W.list_issues(REPO, state="all", since="2020-01-01T00:00:00Z", oldest_first=True)
    assert not reads(gh)


def test_the_roadmap_reads_its_lists_through_rest(gh):
    d = gh.load()
    d["repos"][REPO]["milestones"] = [{"number": 1, "title": "Spring", "state": "open"}]
    gh.save(d)
    data = RM._read_repo(REPO)
    assert [i["number"] for i in data["open"]] == [1]
    assert [i["number"] for i in data["closed"]] == [4]
    assert [m["title"] for m in data["milestones"]] == ["Spring"]
    assert not [c for c in gh.calls() if c["args"][:2] == ["issue", "list"]]


def test_a_failed_read_raises_as_gh_did(gh):
    gh.fail("offline")
    with pytest.raises(W.GhError):
        W.list_issues(REPO, fresh=True)


def test_a_waiting_process_takes_the_builder_s_answer(gh, monkeypatch):
    path = S.snapshot_path(REPO)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Path(path + ".building").write_text("", encoding="utf-8")
    import time
    snap = {"repo": REPO, "at": time.time() + 1, "complete": True, "issues": [{"number": 7, "labels": []}]}

    def sleep(_s):
        Path(path).write_text(json.dumps(snap), encoding="utf-8")
    got = S.snapshot(REPO, sleep=sleep)
    assert got["issues"][0]["number"] == 7 and not reads(gh)


# ---- the pace: stable answers, the write record, 304 ------------------------------------------------------------
def test_repo_view_is_kept_and_a_write_leaves_it(gh, monkeypatch):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"nameWithOwner": "%s"}' % REPO, "")
    kw = dict(text=True, cwd=str(gh.folder))
    view = ["gh", "repo", "view", "--json", "nameWithOwner"]
    P.run(view, runner=runner, cache=True, **kw)
    P.run(["gh", "issue", "comment", "1", "--repo", REPO, "--body", "x"], runner=runner, **kw)
    P.run(view, runner=runner, cache=True, priority=True, **kw)      # a merge may take it too
    assert [c[1:3] for c in calls] == [["repo", "view"], ["issue", "comment"]]
    P.run(["gh", "repo", "edit", REPO, "--enable-rebase-merge"], runner=runner, **kw)
    P.run(view, runner=runner, cache=True, **kw)
    assert [c[1:3] for c in calls][-1] == ["repo", "view"]


def test_a_read_naming_its_repository_is_shared_across_folders(gh, tmp_path):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "[]", "")
    for where in ("a", "b"):
        (tmp_path / where).mkdir()
        P.run(["gh", "issue", "list", "--repo", REPO], runner=runner, cache=True, text=True, cwd=str(tmp_path / where))
    assert len(calls) == 1


def test_repo_of_names_the_repository_a_command_is_pointed_at():
    assert P.repo_of(["gh", "issue", "comment", "1", "--repo", "Example-Org/Notes"]) == "example-org/notes"
    assert P.repo_of(["gh", "api", "-X", "POST", "repos/example-org/notes/issues/1/comments"]) == "example-org/notes"
    assert P.repo_of(["gh", "repo", "edit", "example-org/notes"]) == "example-org/notes"
    assert P.repo_of(["gh", "pr", "merge", "5"], env={}) is None
    assert P.touches_settings(["gh", "api", "-X", "PATCH", "repos/example-org/notes"])
    assert not P.touches_settings(["gh", "api", "-X", "PATCH", "repos/example-org/notes/issues/1"])


def test_a_write_without_a_repository_counts_for_every_one(gh):
    import time
    t = time.time()
    assert not P.written_since(REPO, t)
    P.note_write(["gh", "pr", "merge", "5"], env={})
    assert P.written_since(REPO, t) and P.written_since(OTHER, t)


def test_a_304_is_recorded_as_unchanged_and_not_as_a_failure(gh):
    def runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "HTTP/2.0 304 Not Modified\r\n\r\n", "gh: HTTP 304")
    r = P.run(["gh", "api", "-i", "-X", "GET", "repos/%s/issues" % REPO], runner=runner, text=True)
    assert r.returncode == 1
    assert [e["out"] for e in P.read_log()] == ["unchanged"]


# ---- the usage report: who spent the pace -------------------------------------------------------------------
def test_the_usage_report_names_who_spent_the_pace_before_a_refusal():
    entries = [{"t": 100.0 + i, "out": "ok", "via": "board", "by": "dispatch.py board", "fam": "graphql", "gh": "issue list"}
               for i in range(8)]
    entries += [{"t": 105.0, "out": "ok", "by": "gnomonkit.py work list", "fam": "graphql", "gh": "issue list"}]
    entries += [{"t": 110.0, "out": "refused", "by": "gnomonkit.py work claim", "fam": "graphql", "gh": "issue view"}]
    entries += [{"t": 900.0, "out": "refused", "by": "gnomonkit.py work claim", "fam": "graphql", "gh": "issue view"}]
    s = GH.summarise(entries, 1.0, now=1000.0)
    assert s["exhausted_by"][0] == ("board: dispatch.py board", 1)
    assert ("(no call in the 120 s before)", 1) in s["exhausted_by"]
    assert s["refused_callers"] == [("session: gnomonkit.py work claim", 2)]
    text = GH.text(s)
    assert "Who spent the pace before each refusal" in text and "board: dispatch.py board" in text


def test_the_usage_report_counts_304_answers():
    s = GH.summarise([{"t": 1.0, "out": "unchanged", "fam": "rest", "gh": "api GET repos/o/n/issues"}], 1.0, now=2.0)
    assert s["unchanged"] == 1
    assert "304 Not Modified" in GH.text(s)


# ---- a write typed in a shell (hooks/gh_record.py) -----------------------------------------------------------
def _hook(monkeypatch, command, event="PreToolUse"):
    import io
    import gh_record as H
    payload = {"tool_name": "Bash", "hook_event_name": event, "tool_input": {"command": command}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert H.main() == 0


@pytest.mark.parametrize("command", [
    "gh issue close 1 --repo %s" % REPO,
    "gh issue comment 1 --repo %s --body done" % REPO,
    "gh issue edit 1 --repo %s --add-label gk:owner" % REPO,
    "gh pr merge 5 --rebase --repo %s" % REPO,
    "gh api -X POST repos/%s/issues/1/comments -f body=x" % REPO,
    "gh api repos/%s/issues/1/labels -f labels[]=gk:work" % REPO,          # fields without -X: a POST
    "gh api --method=PATCH repos/%s/issues/1 -f state=closed" % REPO,
    "gh api graphql -f query='mutation { x }'",
    "gh pr frobnicate 5",                                                   # unknown: counted as a write
])
def test_a_write_typed_in_a_shell_makes_the_next_read_ask(gh, monkeypatch, command):
    monkeypatch.delenv("GH_REPO", raising=False)
    W.list_issues(REPO)
    n = len(reads(gh))
    _hook(monkeypatch, command)
    W.list_issues(REPO)
    assert len(reads(gh)) > n


@pytest.mark.parametrize("command", [
    "gh issue list --repo %s" % REPO, "gh pr view 5 --repo %s" % REPO, "gh pr checks 5 --repo %s" % REPO,
    "gh api repos/%s/issues" % REPO, "gh api -X GET repos/%s/issues -f state=open" % REPO,
    "gh api graphql -f query='query { viewer { login } }'", "gh auth status", "gh pr checkout 5",
    "gh run watch 7 --repo %s" % REPO,
])
def test_a_read_typed_in_a_shell_leaves_the_snapshot(gh, monkeypatch, command):
    monkeypatch.delenv("GH_REPO", raising=False)
    W.list_issues(REPO)
    n = len(reads(gh))
    _hook(monkeypatch, command)
    W.list_issues(REPO)
    assert len(reads(gh)) == n


def test_a_shell_write_to_another_repository_leaves_the_snapshot(gh, monkeypatch):
    monkeypatch.delenv("GH_REPO", raising=False)
    W.list_issues(REPO)
    n = len(reads(gh))
    _hook(monkeypatch, "gh issue close 1 --repo %s" % OTHER)
    W.list_issues(REPO)
    assert len(reads(gh)) == n


def test_a_snapshot_built_while_a_shell_write_was_on_its_way_is_dropped_after_it(gh, monkeypatch):
    # The note before the call is older than a snapshot built in between; the note after the call is not.
    monkeypatch.delenv("GH_REPO", raising=False)
    command = "gh issue close 1 --repo %s" % REPO
    _hook(monkeypatch, command)
    W.list_issues(REPO)                       # built after the first note, before the write landed
    n = len(reads(gh))
    _hook(monkeypatch, command, event="PostToolUse")
    W.list_issues(REPO)
    assert len(reads(gh)) > n


def test_the_after_call_hook_notes_but_does_not_record_again(gh, monkeypatch):
    monkeypatch.delenv("GH_REPO", raising=False)
    command = "gh issue close 1 --repo %s" % REPO
    before = len(P.read_log())
    _hook(monkeypatch, command)
    _hook(monkeypatch, command, event="PostToolUse")
    assert len(P.read_log()) == before + 1


def test_a_shell_settings_write_drops_the_kept_repo_view(gh, monkeypatch):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"defaultBranchRef": {"name": "main"}}', "")
    kw = dict(text=True, cwd=str(gh.folder))
    view = ["gh", "repo", "view", REPO, "--json", "defaultBranchRef"]
    P.run(view, runner=runner, cache=True, **kw)
    _hook(monkeypatch, "gh issue comment 1 --repo %s --body x" % REPO)
    P.run(view, runner=runner, cache=True, **kw)
    assert len(calls) == 1                                       # an ordinary write leaves it
    _hook(monkeypatch, "gh repo edit %s --default-branch trunk" % REPO)
    P.run(view, runner=runner, cache=True, **kw)
    assert len(calls) == 2


def test_the_after_call_hook_is_wired_for_shells():
    hooks = json.loads((ROOT / "plugins" / "core" / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    post = [h for b in hooks["PostToolUse"] if "Bash" in b["matcher"].split("|") for h in b["hooks"]]
    assert any("/hooks/gh_record.py" in h["command"] for h in post)


# ---- the visibility is never kept for hours --------------------------------------------------------------------
def test_a_visibility_read_is_not_a_stable_one():
    assert P.is_stable(["gh", "repo", "view", REPO, "--json", "nameWithOwner,defaultBranchRef"])
    assert not P.is_stable(["gh", "repo", "view", REPO, "--json", "visibility"])
    assert not P.is_stable(["gh", "repo", "view", REPO, "--json", "name,isPrivate"])
    assert P.DEFAULTS["stable_cache_seconds"] == 3600.0


# ---- the cache files ---------------------------------------------------------------------------------------------
@pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX")
def test_cache_files_are_readable_by_the_user_only(gh):
    W.list_issues(REPO)
    home = Path(os.environ["GNOMONKIT_HOME"])
    files = list((home / "gh-snapshot").glob("*.json")) + list((home / "gh-etag").glob("*.json"))
    assert files and all((f.stat().st_mode & 0o077) == 0 for f in files)
    P.run(["gh", "issue", "list", "--repo", REPO], runner=lambda c, **k: subprocess.CompletedProcess(c, 0, "[]", ""),
          cache=True, text=True)
    kept = [f for f in Path(P.cache_dir()).glob("*.json") if f.name != "writes.json"]
    assert kept and all((f.stat().st_mode & 0o077) == 0 for f in kept)


def test_a_refused_replace_is_tried_again(gh, monkeypatch, tmp_path):
    real, tries = os.replace, []

    def flaky(a, b):
        tries.append(a)
        if len(tries) < 3:
            raise PermissionError("in use")
        real(a, b)
    monkeypatch.setattr(S.os, "replace", flaky)
    target = tmp_path / "x.json"
    S._write(str(target), {"a": 1}, sleep=lambda s: None)
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1} and len(tries) == 3


def test_a_replace_refused_every_time_leaves_no_file_behind(gh, monkeypatch, tmp_path):
    def refuse(a, b):
        raise PermissionError("in use")
    monkeypatch.setattr(S.os, "replace", refuse)
    where = tmp_path / "w"
    S._write(str(where / "x.json"), {"a": 1}, sleep=lambda s: None)
    assert list(where.iterdir()) == []


def test_the_sweep_deletes_unused_pages_and_leftovers_and_keeps_the_rest(gh):
    W.list_issues(REPO)
    home = Path(os.environ["GNOMONKIT_HOME"])
    etag = home / "gh-etag"
    old, young = etag / ("0" * 64 + ".json"), etag / ("1" * 64 + ".json")
    tmp = etag / "x.json.123.tmp"
    for f in (old, young, tmp):
        f.write_text("{}", encoding="utf-8")
    now = os.path.getmtime(young)
    os.utime(old, (now - S.KEEP_S - 10, now - S.KEEP_S - 10))
    os.utime(tmp, (now - S.LEFTOVER_S - 10, now - S.LEFTOVER_S - 10))
    assert S.sweep(now=now, force=True) == 2
    assert not old.exists() and not tmp.exists() and young.exists()
    assert list((home / "gh-snapshot").glob("*.json"))
    assert S.sweep(now=now) == 0                                 # not again within the hour


def test_a_page_served_by_a_304_is_kept_by_the_sweep(gh, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GH_LIST_CACHE_SECONDS", "0")
    W.list_issues(REPO)
    page = S.etag_path("repos/%s/issues" % REPO, {"state": "open", "per_page": 100})
    os.utime(page, (1.0, 1.0))
    W.list_issues(REPO)                                          # answered 304
    assert os.path.getmtime(page) > 1.0


# ---- shell forms the hook must not miss (second review) ----------------------------------------------------------
@pytest.mark.parametrize("command", [
    # a GraphQL mutation written over several lines: the split cuts the quoted query
    "gh api graphql -f query='\nmutation { closeIssue(input:{issueId:\"X\"}) { clientMutationId } }'",
    "gh api graphql -f query='query { a; b } mutation { c }'",
    # gh inside another shell's command string, a command substitution, backticks or a subshell
    'bash -c "gh pr merge 5 --repo %s"' % REPO,
    "sh -c 'gh issue close 1 --repo %s'" % REPO,
    'pwsh -Command "gh issue close 1 --repo %s"' % REPO,
    "out=$(gh issue close 3 --repo %s)" % REPO,
    "out=`gh issue close 3 --repo %s`" % REPO,
    "(gh issue close 3 --repo %s)" % REPO,
    "echo x; out=$(gh issue close 3)",
    'gh api repos/%s/issues/1 -H "X-HTTP-Method-Override: PATCH"' % REPO,
])
def test_a_shell_write_in_any_form_makes_the_next_read_ask(gh, monkeypatch, command):
    monkeypatch.delenv("GH_REPO", raising=False)
    W.list_issues(REPO)
    n = len(reads(gh))
    _hook(monkeypatch, command)
    W.list_issues(REPO)
    assert len(reads(gh)) > n


def test_an_inline_gh_repo_is_the_repository_written_to(gh, monkeypatch):
    # the session's own GH_REPO names another repository; the command's inline one wins
    monkeypatch.setenv("GH_REPO", OTHER)
    W.list_issues(REPO)
    n = len(reads(gh))
    _hook(monkeypatch, "GH_REPO=%s gh issue close 1" % REPO)
    W.list_issues(REPO)
    assert len(reads(gh)) > n


def test_a_shell_line_the_hook_cannot_read_counts_as_a_write_to_every_repository(gh, monkeypatch):
    monkeypatch.delenv("GH_REPO", raising=False)
    W.list_issues(REPO)
    W.list_issues(OTHER)
    n = len(reads(gh))
    _hook(monkeypatch, "gh issue close 1 --repo %s --comment 'unbalanced" % OTHER)
    W.list_issues(REPO)
    assert len(reads(gh)) > n


def test_nested_gh_commands_are_found():
    import gh_record as H
    assert H.gh_commands('bash -c "gh pr merge 5 --repo o/r"') == [["gh", "pr", "merge", "5", "--repo", "o/r"]]
    assert H.gh_commands("x=$(gh issue close 3)") == [["gh", "issue", "close", "3"]]
    assert H.gh_commands("x=`gh pr view 3`") == [["gh", "pr", "view", "3"]]
