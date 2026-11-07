"""The owner queue: `gnomonkit work owner`, and what dispatch and the board make of it.

Synthetic data only: made-up repositories (example-org/...) in the JSON file tests/fake_gh.py serves as
the only `gh` on PATH, made-up session names, and a fake `claude` for the dispatch end-to-end cases.
Secret-shaped strings are built from fragments at run time.
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_gh  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _owner_queue as OQC  # noqa: E402
from gnomonkit_cmds import work  # noqa: E402
from interjector import board as B  # noqa: E402
from interjector import ownerq as Q  # noqa: E402
import ij_reply_check as RC  # noqa: E402

REPO = "example-org/private-notes"
OTHER = "example-org/other-notes"
PUBLIC = "example-org/public-site"


@pytest.fixture
def gh(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")):
            monkeypatch.delenv(k, raising=False)
    fake = fake_gh.install(tmp_path / "gh")
    monkeypatch.setenv("PATH", str(fake.bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_GH_DIR", str(fake.folder))
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_MACHINE_LABEL", "lab-box")
    project = tmp_path / "projects" / "sample-app"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    C._CACHE.clear()
    work._VISIBILITY.clear()
    fake.project = project
    fake.repo(REPO)
    fake.repo(OTHER)
    fake.repo(PUBLIC, visibility="PUBLIC")
    yield fake
    C._CACHE.clear()
    work._VISIBILITY.clear()


def owner(capsys, *argv):
    rc = gnomonkit.main(["work", "owner", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def file_step(capsys, title, session, command="", body="", repo=REPO):
    argv = ["file", "--repo", repo, "--title", title, "--as", session, "--json"]
    if command:
        argv += ["--command", command]
    if body:
        argv += ["--body", body]
    rc, out, err = owner(capsys, *argv)
    assert rc == 0, err
    return json.loads(out)


# ---- core: filing -----------------------------------------------------------------------------------
def test_file_makes_one_labelled_item_and_a_comment_with_the_command(gh, capsys):
    r = file_step(capsys, "Sign in to the package registry", "sub:a/login", command="registry login --web",
                  body="The login opens a browser page.")
    assert r["created"] is True and r["ref"] == REPO + "#1"
    issue = gh.get(REPO, 1)
    assert gh.labels_of(REPO, 1) == {"gk:owner"}                  # not a work item: the history index skips it
    assert len(issue["comments"]) == 1
    text = issue["comments"][0]["body"]
    assert "sub:a/login" in text and "registry login --web" in text and "opens a browser page" in text
    assert 'kind="owner"' in text and 'session="sub:a/login"' in text


def test_asking_again_adds_a_comment_to_the_same_item(gh, capsys):
    a = file_step(capsys, "Approve the release key", "sub:a/release", command="gnomonkit approve key")
    b = file_step(capsys, "  approve the   release KEY ", "sub:b/release", command="gnomonkit approve key")
    c = file_step(capsys, "Approve the release key", "sub:a/release", command="gnomonkit approve key")
    assert a["created"] and not b["created"] and not c["created"]
    assert a["number"] == b["number"] == c["number"] == 1
    assert len(gh.get(REPO, 1)["comments"]) == 3                 # one comment per occurrence
    assert list(gh.load()["repos"][REPO]["issues"]) == ["1"]


def test_a_different_title_is_a_different_item(gh, capsys):
    file_step(capsys, "Step one", "s1")
    assert file_step(capsys, "Step two", "s1")["number"] == 2


def test_body_file_and_default_repository(gh, capsys, tmp_path):
    gh.repo(REPO, cwd=gh.project)                                 # the project's own repository, private
    f = tmp_path / "why.md"
    f.write_text("Click Allow on the settings page.", encoding="utf-8")
    rc, out, err = owner(capsys, "file", "--title", "Click Allow", "--body-file", str(f), "--as", "s1")
    assert rc == 0, err
    assert "Click Allow on the settings page." in gh.get(REPO, 1)["comments"][0]["body"]


def test_a_public_repository_is_always_refused(gh, capsys, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_PROFILE_WORK_ALLOW_PUBLIC", PUBLIC)    # a profile that allows work items there
    gh.load()
    rc, out, err = owner(capsys, "file", "--repo", PUBLIC, "--title", "x", "--as", "s1")
    assert rc != 0 and "public" in err
    assert not [w for w in gh.writes() if w[:2] == ["issue", "create"]]
    rc, out, err = owner(capsys, "list", "--repo", PUBLIC)
    assert rc != 0 and "public" in err


def test_secrets_are_scrubbed_before_anything_is_sent(gh, capsys):
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    file_step(capsys, "Paste the token %s" % token, "s1", command="login --token %s" % token, body="key %s" % token)
    sent = json.dumps(gh.load())
    assert token not in sent


def test_a_title_is_required(gh, capsys):
    rc, out, err = owner(capsys, "file", "--repo", REPO, "--title", "   ", "--as", "s1")
    assert rc != 0 and "title" in err


# ---- core: reading and clearing ----------------------------------------------------------------------
def queue(capsys, *repos):
    argv = ["list", "--json"]
    for r in repos:
        argv += ["--repo", r]
    rc, out, err = owner(capsys, *argv)
    assert rc == 0, err
    return json.loads(out)["items"]


def test_list_counts_distinct_sessions_and_sorts_most_blocked_first(gh, capsys):
    file_step(capsys, "Solo step", "s1", command="do solo")
    file_step(capsys, "Shared step", "s1", command="do shared")
    file_step(capsys, "Shared step", "s2", command="do shared")
    file_step(capsys, "Shared step", "s2", command="do shared")           # same session twice: still two blocked
    file_step(capsys, "Third step", "s3", repo=OTHER)
    items = queue(capsys, REPO, OTHER)
    assert items[0]["title"] == "Shared step"                  # the others tie on one blocked session
    assert sorted(i["title"] for i in items[1:]) == ["Solo step", "Third step"]
    shared = items[0]
    assert shared["blocked"] == 2 and shared["asks"] == 3 and shared["sessions"] == ["s1", "s2"]
    assert shared["command"] == "do shared" and shared["ref"] == REPO + "#2"


def test_list_text_output(gh, capsys):
    file_step(capsys, "Solo step", "s1")
    rc, out, err = owner(capsys, "list", "--repo", REPO)
    assert rc == 0 and "Solo step" in out and "s1" in out
    gh.load()
    rc, out, err = owner(capsys, "list", "--repo", OTHER)
    assert rc == 0 and "nothing needs the owner" in out


def test_done_clears_the_item_and_closing_the_issue_does_too(gh, capsys):
    file_step(capsys, "Step A", "s1")
    file_step(capsys, "Step B", "s1")
    rc, out, err = owner(capsys, "done", "%s#1" % REPO, "--note", "logged in")
    assert rc == 0 and "cleared" in out
    assert gh.get(REPO, 1)["state"] == "CLOSED"
    assert "logged in" in gh.get(REPO, 1)["comments"][-1]["body"]
    d = gh.load()
    d["repos"][REPO]["issues"]["2"]["state"] = "CLOSED"           # closed by hand on GitHub
    gh.save(d)
    assert queue(capsys, REPO) == []
    assert file_step(capsys, "Step A", "s9")["created"] is True   # a cleared step can be asked for again


def test_done_refuses_an_issue_that_is_not_an_owner_step(gh, capsys):
    gh.issue(REPO, 7, "Ordinary work", labels=("gk:work",))
    rc, out, err = owner(capsys, "done", "%s#7" % REPO)
    assert rc != 0 and "not an owner step" in err
    assert gh.get(REPO, 7)["state"] == "OPEN"


def test_split_occurrence_reads_back_what_was_written():
    text = OQC.occurrence_text("s1", "Some words.", "run `thing` ```fenced```")
    command, detail = OQC.split_occurrence(text + "\n\n<sub>footer</sub>\n<!-- gk:work kind=\"owner\" -->")
    assert command == "run `thing` ```fenced```" and detail == "Some words."


# ---- the dispatch side --------------------------------------------------------------------------------
def runner_for(data):
    """A stand-in for ownerq.run_core: `data` maps (verb, repo) to the items its `owner list` returns."""
    calls = []

    def run(cwd, *argv):
        calls.append(argv)
        if argv[:2] == ("owner", "list"):
            repo = argv[argv.index("--repo") + 1] if "--repo" in argv else None
            return 0, json.dumps({"items": data.get(("owner", repo), [])}), ""
        if argv[:1] == ("list",):
            return 0, json.dumps({"items": data.get(("work", argv[argv.index("--repo") + 1]), [])}), ""
        return 1, "", "unknown"
    run.calls = calls
    return run


def item(ref, sessions, title="A step", **kw):
    return {"ref": ref, "repo": ref.split("#")[0], "number": int(ref.split("#")[1]), "title": title,
            "sessions": sessions, "blocked": len(sessions), "asks": len(sessions), "url": "https://github.com/%s/issues/%s"
            % (ref.split("#")[0], ref.split("#")[1]), "command": kw.get("command", ""), "detail": "",
            "last_asked": kw.get("last_asked", 1), "last_asked_age": "5m"}


def git_folder(tmp_path, name, remote):
    import subprocess
    d = tmp_path / name
    d.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=d, check=True, stdin=subprocess.DEVNULL)
    subprocess.run(["git", "remote", "add", "origin", remote], cwd=d, check=True, stdin=subprocess.DEVNULL)
    return d


def test_fetch_reads_each_repository_once_and_orders_by_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    a = git_folder(tmp_path, "a", "https://github.com/%s.git" % REPO)
    a2 = git_folder(tmp_path, "a2", "git" + "@" + "github.com:%s.git" % REPO)          # a second clone of the same repository
    b = git_folder(tmp_path, "b", "https://github.com/%s" % OTHER)
    plain = tmp_path / "plain"
    plain.mkdir()
    run = runner_for({("owner", REPO): [item(REPO + "#1", ["s1"]), item(REPO + "#2", ["s1", "s2"])],
                      ("owner", OTHER): [item(OTHER + "#4", ["s3", "s4", "s5"])],
                      ("owner", None): [item(REPO + "#1", ["s1"])],                # core's default repository
                      ("work", REPO): [{"ref": REPO + "#9", "repo": REPO, "number": 9, "title": "W", "state": "open"}]})
    got = Q.fetch([a, a2, b, plain, "", str(tmp_path / "missing")], with_work=True, runner=run)
    assert [i["ref"] for i in got["owner"]] == [OTHER + "#4", REPO + "#2", REPO + "#1"]
    assert [i["ref"] for i in got["work"]] == [REPO + "#9"]
    listed = [c[c.index("--repo") + 1] for c in run.calls if c[:2] == ("owner", "list") and "--repo" in c]
    assert sorted(listed) == sorted([REPO, OTHER])                           # a repository is asked once


def test_fetch_is_silent_when_core_fails_or_the_lookup_is_off(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    a = git_folder(tmp_path, "a", "https://github.com/%s.git" % REPO)
    assert Q.fetch([a], runner=lambda cwd, *argv: (2, "", "gh is not logged in")) == {"owner": [], "work": []}
    assert Q.fetch([a], runner=lambda cwd, *argv: (0, "not json", "")) == {"owner": [], "work": []}
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "off")
    boom = runner_for({})
    assert Q.fetch([a], runner=boom) == {"owner": [], "work": []} and boom.calls == []


def test_sessions_are_matched_by_name_or_by_the_short_id_in_a_default_name():
    items = [item(REPO + "#1", ["sub:p/job"]), item(REPO + "#2", ["sample-app:5e55a0f1", "other"])]
    rows = [{"name": "sub:p/job", "id": "x"}, {"name": "renamed", "id": "5e55a0f1-0000"}, {"name": "idle", "id": "q"}]
    Q.attach(rows, items)
    assert rows[0]["owner_items"] == [REPO + "#1"]
    assert rows[1]["owner_items"] == [REPO + "#2"]
    assert rows[2]["owner_items"] == []


def test_text_lines_lead_with_the_count_and_show_the_command():
    lines = Q.text_lines([item(REPO + "#2", ["s1", "s2"], "Approve it", command="gnomonkit approve it")])
    assert lines[0] == "Needs you: 1 step, 2 sessions blocked"
    assert any("run: gnomonkit approve it" in x for x in lines)
    assert Q.text_lines([]) == []


def board_data(owner_items, work_items=()):
    return {"generated": 1_700_000_000.0, "error": None, "counts": {"waiting": 1, "busy": 0, "idle": 0, "ended": 0},
            "hidden": {"empty": 0, "archived": 0}, "owner_queue": owner_items, "open_work": list(work_items),
            "sessions": [{"key": "k", "name": "sub:p/job", "kind": "background", "state": "waiting", "cwd": "/x",
                          "owner_items": [REPO + "#2"], "waitingFor": "approval"}]}


def test_board_page_shows_the_queue_with_the_exact_command_escaped():
    page = B.render(board_data(
        [item(REPO + "#2", ["s1", "s2"], "Approve <b>it</b>", command="gnomonkit approve <key> && echo ok")],
        [{"repo": REPO, "number": 9, "title": "Importer", "state": "active", "stale": False}]))
    assert "Needs you" in page and "2 sessions blocked" in page
    assert "<pre>gnomonkit approve &lt;key&gt; &amp;&amp; echo ok</pre>" in page
    assert "Approve &lt;b&gt;it&lt;/b&gt;" in page and "Approve <b>it</b>" not in page
    assert "needs you for <b>%s</b>" % (REPO + "#2") in page
    assert "1 step only you can take" in page
    assert "#9" in page and "Importer" in page and "%s: 1 open work item" % REPO in page
    assert "<script" not in page and "http://" not in page.replace("http://www.w3.org", "")


def test_board_page_without_a_queue_is_unchanged_in_shape():
    page = B.render(board_data([]))
    assert '<h2 class="group">Needs you</h2>' not in page and "only you can take" not in page


def test_collect_adds_the_queue_and_marks_the_blocked_session(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    monkeypatch.setattr(B, "fetch_agents", lambda: ([{"name": "sub:p/job", "kind": "background", "status": "busy",
                                                      "cwd": str(tmp_path), "id": "bg01", "sessionId": "abc"}], None))
    monkeypatch.setattr(Q, "fetch", lambda folders, with_work=False, runner=None:
                        {"owner": [item(REPO + "#2", ["sub:p/job"])], "work": []})
    data = B.collect()
    assert [r["owner_items"] for r in data["sessions"]] == [[REPO + "#2"]]
    assert data["owner_queue"][0]["ref"] == REPO + "#2" and data["open_work"] == []
    assert "owner_queue" in json.loads(json.dumps(data))                    # the --json shape
    assert B.collect(queue=False)["owner_queue"] == []


# ---- the reply check -----------------------------------------------------------------------------------
def test_reply_check_points_an_owner_steps_list_at_the_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    reply = "Done with the build.\n\n## Owner steps\n" + "".join("%d. Do thing %d\n" % (i, i) for i in range(1, 12))
    note = RC.check("sid", "p1", reply)
    assert note and "needs-owner" in note and "dispatch.py board" in note
    plain = "Summary line.\n" + "".join("line %d\n" % i for i in range(40))
    note = RC.check("sid", "p1", plain)
    assert note and "needs-owner" not in note                               # a long reply without such a list


# ---- dispatch end to end -------------------------------------------------------------------------------
from test_session_dispatch import env as dispatch_env  # noqa: E402,F401  (a fixture)


def test_dispatch_files_lists_and_clears_through_core(dispatch_env, gh, tmp_path):
    run = dispatch_env["run"]
    extra = {"GNOMONKIT_OWNER_QUEUE": "on", "FAKE_GH_DIR": str(gh.folder), "GNOMONKIT_MACHINE_LABEL": "lab-box",
             "PATH": str(gh.bindir) + os.pathsep + dispatch_env["env"]["PATH"]}
    rc, out, err = run("needs-owner", "--repo", REPO, "--title", "Sign in", "--command", "registry login",
                       "--name", "sub:p/job", env_extra=extra)
    assert rc == 0, err
    assert "filed owner step %s#1" % REPO in out
    rc, out, err = run("needs-owner", "list", "--repo", REPO, "--json", env_extra=extra)
    assert rc == 0, err
    items = json.loads(out)["items"]
    assert items[0]["sessions"] == ["sub:p/job"] and items[0]["command"] == "registry login"
    rc, out, err = run("needs-owner", "done", "%s#1" % REPO, "--note", "done by hand", env_extra=extra)
    assert rc == 0 and "cleared" in out, err
    rc, out, err = run("needs-owner", "list", "--repo", REPO, env_extra=extra)
    assert "nothing needs the owner" in out
    rc, out, err = run("needs-owner", env_extra=extra)                       # no title
    assert rc == 2 and "--title" in err
    rc, out, err = run("needs-owner", "done", env_extra=extra)
    assert rc == 2 and "give the item" in err


def test_dispatch_list_shows_the_queue_next_to_the_sessions(dispatch_env, gh, tmp_path):
    run = dispatch_env["run"]
    folder = git_folder(tmp_path, "proj", "https://github.com/%s.git" % REPO)
    dispatch_env["agents"]([{"pid": 7, "cwd": str(folder), "kind": "background", "startedAt": 1, "id": "bg07",
                             "sessionId": "0000-7", "name": "sub:p/job", "status": "waiting", "state": "working",
                             "waitingFor": "approval"}])
    extra = {"GNOMONKIT_OWNER_QUEUE": "on", "FAKE_GH_DIR": str(gh.folder), "GNOMONKIT_MACHINE_LABEL": "lab-box",
             "PATH": str(gh.bindir) + os.pathsep + dispatch_env["env"]["PATH"]}
    rc, out, err = run("needs-owner", "--repo", REPO, "--title", "Sign in", "--command", "registry login",
                       "--name", "sub:p/job", env_extra=extra)
    assert rc == 0, err
    rc, out, err = run("list", env_extra=extra)
    assert rc == 0, err
    assert "Needs you: 1 step, 1 session blocked" in out and "run: registry login" in out
    rc, out, err = run("list", "--json", env_extra=extra)
    assert json.loads(out)[0]["owner_items"] == [REPO + "#1"]
    rc, out, err = run("list", env_extra={**extra, "GNOMONKIT_OWNER_QUEUE": "off"})
    assert "Needs you" not in out


def test_dispatch_board_writes_a_page_and_json(dispatch_env, gh, tmp_path):
    run = dispatch_env["run"]
    folder = git_folder(tmp_path, "proj", "https://github.com/%s.git" % REPO)
    dispatch_env["agents"]([{"pid": 7, "cwd": str(folder), "kind": "background", "startedAt": 1, "id": "bg07",
                             "sessionId": "0000-7", "name": "sub:p/job", "status": "waiting", "state": "working"}])
    extra = {"GNOMONKIT_OWNER_QUEUE": "on", "FAKE_GH_DIR": str(gh.folder), "GNOMONKIT_MACHINE_LABEL": "lab-box",
             "PATH": str(gh.bindir) + os.pathsep + dispatch_env["env"]["PATH"]}
    run("needs-owner", "--repo", REPO, "--title", "Sign in", "--command", "registry login", "--name", "sub:p/job",
        env_extra=extra)
    page = tmp_path / "out" / "board.html"
    rc, out, err = run("board", "--html", str(page), env_extra=extra)
    assert rc == 0, err
    text = page.read_text(encoding="utf-8")
    assert "registry login" in text and "1 session blocked" in text
    rc, out, err = run("board", "--json", env_extra=extra)
    assert json.loads(out)["owner_queue"][0]["title"] == "Sign in"
    rc, out, err = run("board", "--html", "--json", env_extra=extra)
    data = json.loads(out)
    assert data["owner_queue"][0]["title"] == "Sign in" and data["sessions"][0]["owner_items"] == [REPO + "#1"]
    rc, out, err = run("board", "--watch", "0", env_extra=extra)
    assert rc == 2 and "above 0" in err
