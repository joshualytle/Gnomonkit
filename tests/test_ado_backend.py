"""Azure DevOps as the backend for corrections and work items, against tests/fake_ado.py.

Synthetic only: a REST server on a loopback port, made-up organizations (example-org) and no `gh` on PATH.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_ado  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _ado  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _work_source as W  # noqa: E402
from gnomonkit_cmds import work  # noqa: E402

SCRIPT = Path(CORE) / "skills" / "learned-triggers" / "file_correction.py"
REPO = "dev.azure.com/example-org/Sample Board".replace(" ", "%20")
SID = "5e55a0f1-0000-4000-8000-000000000002"


@pytest.fixture
def ado(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")):
            monkeypatch.delenv(k, raising=False)
    empty = tmp_path / "nobin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))             # no gh, no git: nothing but REST
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_MACHINE_LABEL", "lab-box")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("GNOMONKIT_ADO_TOKEN", fake_ado.PAT_VALUE)
    here = tmp_path / "projects" / "sample-app"
    here.mkdir(parents=True)
    monkeypatch.chdir(here)
    with fake_ado.FakeAdo() as fake:
        fake.project("example-org", "Sample%20Board".replace("%20", " "))
        monkeypatch.setenv("GNOMONKIT_ADO_URL", fake.url)
        C._CACHE.clear()
        work._VISIBILITY.clear()
        fake.tmp = tmp_path
        yield fake
    C._CACHE.clear()
    work._VISIBILITY.clear()


def cli(capsys, *argv):
    rc = gnomonkit.main(["work", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def correction(ado, monkeypatch, *args, repo=REPO, token=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_"))}
    env.update({"GNOMONKIT_ADO_URL": ado.url, "GNOMONKIT_ADO_TOKEN": token or fake_ado.PAT_VALUE,
                "GNOMONKIT_HOME": str(ado.tmp / "gk"), "CLAUDE_PLUGIN_OPTION_CORRECTIONS_REPO": repo})
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)


# ---- naming ----------------------------------------------------------------------------------------
def test_only_a_dev_azure_project_selects_the_backend():
    assert _ado.parse("dev.azure.com/example-org/Sample%20Board") == ("example-org", "Sample%20Board")
    assert _ado.parse("https://example-org" + chr(64) + "dev.azure.com/example-org/proj/_git/repo") == ("example-org", "proj")
    assert _ado.parse("https://dev.azure.com/example-org/proj/_workitems/edit/5") == ("example-org", "proj")
    assert _ado.canonical("https://dev.azure.com/example-org/proj/") == "dev.azure.com/example-org/proj"
    for not_ado in ("example-org/notes", "dev.azure.com/example-org", "github.com/example-org/x", "", None):
        assert _ado.parse(not_ado) is None


def test_settings_accept_the_url_form_and_only_there():
    assert C.check_value(C.SCHEMA_BY_KEY["work.repo"], "dev.azure.com/example-org/proj") is None
    assert C.check_value(C.SCHEMA_BY_KEY["corrections.repo"], "example-org/notes") is None
    assert C.check_value(C.SCHEMA_BY_KEY["corrections.repo"], "dev.azure.com/example-org/") is not None
    assert C.check_value(C.SCHEMA_BY_KEY["projects.reference_repo"], "dev.azure.com/example-org/proj") is not None


def test_markdown_survives_the_html_field():
    text = "## Goal\n\nUse <b>tags</b> & `code`\n\n```\n<pre>x</pre>\n```\n"
    assert _ado.from_html(_ado.to_html(text)) == text
    assert _ado.from_html("<div>one</div><div>two &amp; three</div>") == "one\ntwo & three"


# ---- corrections ------------------------------------------------------------------------------------
def test_list_orders_by_comment_count_through_wiql_and_a_batch_get(ado, monkeypatch):
    a = ado.item("example-org", "Sample Board", "Ask fewer questions", tags=["learned-trigger"], comments=["x"])
    b = ado.item("example-org", "Sample Board", "Search history first", tags=["learned-trigger"],
                 comments=["x", "y", "z"])
    ado.item("example-org", "Sample Board", "Not a correction", tags=["other"])
    ado.item("example-org", "Sample Board", "Finished one", tags=["learned-trigger"], state="Done")
    r = correction(ado, monkeypatch, "list")
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.startswith("#")]
    assert lines[0].startswith("#%d  repeated 3x" % b) and lines[1].startswith("#%d  repeated 1x" % a)
    assert len(lines) == 2
    wiql = next(q for q in ado.requests if "wiql" in q[1])
    assert wiql[0] == "POST" and "[System.Tags] CONTAINS 'learned-trigger'" in wiql[3]["query"]
    assert wiql[3]["query"].split(" ORDER BY ")[0].count("ORDER BY") == 0 and " ORDER BY " in wiql[3]["query"]
    assert "'Done'" in wiql[3]["query"]                            # the closed state came from the process
    batch = [q for q in ado.requests if q[0] == "GET" and q[1].endswith("/wit/workitems")]
    assert batch and "System.CommentCount" in batch[0][2]["fields"]


def test_new_files_an_item_with_the_tag_and_a_redacted_body(ado, monkeypatch):
    body = ado.tmp / "b.md"
    body.write_text("You skipped the check. password=" + "hunter2" + "secret", encoding="utf-8")
    r = correction(ado, monkeypatch, "new", "--title", "Check before saying done", "--body-file", str(body))
    assert r.returncode == 0, r.stderr
    n = int(r.stdout.strip().rsplit("/", 1)[1])
    it = ado.get("example-org", "Sample Board", n)
    assert it["fields"]["System.Tags"] == "learned-trigger" and it["fields"]["System.WorkItemType"] == "Issue"
    text = _ado.from_html(it["fields"]["System.Description"])
    assert "[redacted]" in text and "hunter2" not in text
    assert r.stdout.strip().startswith("https://dev.azure.com/example-org/")


def test_repeat_adds_one_comment_and_the_count_follows(ado, monkeypatch):
    n = ado.item("example-org", "Sample Board", "Check first", tags=["learned-trigger"])
    body = ado.tmp / "b.md"
    body.write_text("Again: you did not check.", encoding="utf-8")
    assert correction(ado, monkeypatch, "repeat", str(n), "--body-file", str(body)).returncode == 0
    assert correction(ado, monkeypatch, "repeat", str(n), "--body-file", str(body)).returncode == 0
    it = ado.get("example-org", "Sample Board", n)
    assert it["fields"]["System.CommentCount"] == 2
    r = correction(ado, monkeypatch, "list")
    assert "#%d  repeated 2x" % n in r.stdout


def test_a_public_project_is_refused_before_anything_is_written(ado, monkeypatch):
    ado.project("example-org", "Open Board", "public")
    body = ado.tmp / "b.md"
    body.write_text("text", encoding="utf-8")
    r = correction(ado, monkeypatch, "new", "--title", "t", "--body-file", str(body),
                   repo="dev.azure.com/example-org/Open%20Board")
    assert r.returncode == 2 and "not private" in r.stderr
    assert ado.writes() == []


def test_a_token_without_scope_says_what_scope_it_needs(ado, monkeypatch):
    r = correction(ado, monkeypatch, "list", token="-".join(["not", "the", "right", "one"]))
    assert r.returncode == 2 and "Read & write" in r.stderr
    ado.signin_page = True
    r = correction(ado, monkeypatch, "list", token="-".join(["not", "the", "right", "one"]))
    assert r.returncode == 2 and "sign-in page" in r.stderr


def test_a_prefix_tag_would_match_nothing_so_each_tag_is_queried_exactly(ado):
    ado.item("example-org", "Sample Board", "x", tags=["gk:work", "gk:active"])
    p = _ado.Project(REPO)
    assert p.wiql("gk:work") != [] and p.wiql("gk:active") != []
    assert p.wiql("gk:") == []


def test_the_process_decides_type_and_closed_state(ado, monkeypatch):
    ado.project("example-org", "Agile Board", process=fake_ado.AGILE)
    p = _ado.Project("dev.azure.com/example-org/Agile%20Board")
    assert p.work_item_type() == "Task" and p.closed_state("User Story") == "Closed"
    assert sorted(p.done_states("User Story")) == ["Closed", "Removed"]
    monkeypatch.setenv("GNOMONKIT_ADO_WORK_ITEM_TYPE", "User Story")
    assert _ado.Project("dev.azure.com/example-org/Agile%20Board").work_item_type() == "User Story"
    monkeypatch.setenv("GNOMONKIT_ADO_WORK_ITEM_TYPE", "Bug")
    with pytest.raises(_ado.AdoError):
        _ado.Project("dev.azure.com/example-org/Agile%20Board").work_item_type()
    ado.project("example-org", "Odd Board", process={"Widget": [("A", "Proposed"), ("B", "Completed")]})
    with pytest.raises(_ado.AdoError, match="ado.work_item_type"):
        _ado.Project("dev.azure.com/example-org/Odd%20Board").work_item_type()


def test_git_credential_is_the_token_when_none_is_set(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_ADO_TOKEN", raising=False)
    monkeypatch.delenv("GNOMONKIT_ADO_URL", raising=False)
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["input"] = argv, kw.get("input")
        return subprocess.CompletedProcess(argv, 0, "protocol=https\nhost=dev.azure.com\nusername=x\npassword=abc123\n", "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _ado.token() == "abc123"
    assert seen["argv"] == ["git", "credential", "fill"] and "host=dev.azure.com" in seen["input"]


def test_the_url_override_must_be_https_or_loopback(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_ADO_URL", "http://example.invalid")
    with pytest.raises(_ado.AdoError):
        _ado.base_url()


# ---- gnomonkit work ---------------------------------------------------------------------------------
def test_work_new_claim_note_close_round_trip_without_gh(ado, capsys):
    rc, out, err = cli(capsys, "new", "Skip empty rows", "--goal", "Rows with no cells are ignored.",
                       "--done-when", "The sample imports cleanly.", "--repo", REPO)
    assert rc == 0, err
    n = int(out.split("#")[1].split(":")[0])
    ref = "%s#%d" % (REPO, n)
    it = ado.get("example-org", "Sample Board", n)
    assert it["fields"]["System.Tags"] == "gk:work; gk:open"
    assert work.get_section(_ado.from_html(it["fields"]["System.Description"]), "Goal") == "Rows with no cells are ignored."

    rc, out, err = cli(capsys, "claim", ref, "--as", "sub:test/one")
    assert rc == 0, err
    assert sorted(it["fields"]["System.Tags"].split("; ")) == ["gk:active", "gk:work"]
    assert work.get_section(_ado.from_html(it["fields"]["System.Description"]), "State").startswith("active: claimed by")

    assert cli(capsys, "note", ref, "Read the importer.")[0] == 0
    rc, out, err = cli(capsys, "show", ref, "--json")
    assert rc == 0, err
    v = json.loads(out)
    assert v["state"] == "active" and v["claimed_by"] == "sub:test/one" and v["comment_count"] == 2
    assert "Read the importer." in v["comments"][-1]["body"]

    rc, out, err = cli(capsys, "list", "--repo", REPO)
    assert rc == 0 and "#%d" % n in out and "active" in out

    assert cli(capsys, "next", ref, "Write the test.")[0] == 0
    rc, out, err = cli(capsys, "close", ref, "--note", "Shipped.")
    assert rc == 0, err
    assert it["fields"]["System.State"] == "Done"
    assert "gk:active" not in it["fields"]["System.Tags"]
    assert cli(capsys, "list", "--repo", REPO)[1].count("#%d" % n) == 0           # closed items leave the list
    assert cli(capsys, "list", "--repo", REPO, "--all")[1].count("#%d" % n) == 1


def test_work_refs_and_urls_for_ado(ado, capsys):
    n = ado.item("example-org", "Sample Board", "Existing", tags=["gk:work", "gk:open"])
    for ref in ("%s#%d" % (REPO, n), "https://dev.azure.com/example-org/Sample%%20Board/_workitems/edit/%d" % n):
        rc, out, err = cli(capsys, "show", ref)
        assert rc == 0 and "Existing" in out, err
    assert work.parse_ref("dev.azure.com/example-org/proj#5") == ("dev.azure.com/example-org/proj", 5)


def test_work_default_repository_can_be_the_ado_project(ado, capsys, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_WORK_REPO", REPO)
    ado.item("example-org", "Sample Board", "Found without --repo", tags=["gk:work", "gk:open"])
    rc, out, err = cli(capsys, "list")
    assert rc == 0, err
    assert "Found without --repo" in out


def test_a_public_project_is_refused_for_work_items(ado, capsys):
    ado.project("example-org", "Open Board", "public")
    rc, out, err = cli(capsys, "list", "--repo", "dev.azure.com/example-org/Open%20Board")
    assert rc == 2 and "public" in err


def test_an_item_from_another_project_is_not_found(ado, capsys):
    ado.project("example-org", "Other Board")
    n = ado.item("example-org", "Other Board", "Elsewhere", tags=["gk:work"])
    rc, out, err = cli(capsys, "show", "%s#%d" % (REPO, n))
    assert rc == 2


def test_the_owner_queue_stays_on_github(ado, capsys):
    rc, out, err = cli(capsys, "owner", "list", "--repo", REPO)
    assert rc == 2 and "GitHub" in err


def test_history_records_come_from_an_ado_project(ado):
    n = ado.item("example-org", "Sample Board", "Indexed item", tags=["gk:work", "gk:active"],
                 body=_ado.to_html("## Goal\n\nSomething."), comments=[_ado.to_html("a note")])
    recs = list(W.records(REPO))
    ids = [r["id"] for r in recs]
    assert "work:%s#%d" % (REPO, n) in ids and len(recs) == 2
    assert "Something." in recs[0]["text"] and recs[0]["origin"].endswith("/_workitems/edit/%d" % n)
