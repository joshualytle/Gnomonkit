"""gnomonkit audit: layout, portable skills, overlay setup, the report, and the confirmed copy.

Synthetic data only: every project and overlay is built under pytest's tmp_path.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import audit as A  # noqa: E402
from gnomonkit_cmds import overlay as O  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("CLAUDE_PLUGIN_OPTION_") or k.startswith("GNOMONKIT_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setattr(O, "github_visibility", lambda slug: None)
    C._CACHE.clear()
    yield
    C._CACHE.clear()


def cli(capsys, *argv):
    rc = gnomonkit.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return rc, out, err


def write(path, text):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "w", encoding="utf-8") as fh:
        fh.write(text)


def skill(root, name, body, desc="Use when doing the example thing."):
    write(os.path.join(str(root), ".claude", "skills", name, "SKILL.md"),
          "---\nname: %s\ndescription: %s\n---\n\n%s\n" % (name, desc, body))


def make_project(tmp_path):
    proj = tmp_path / "widgets"
    write(proj / "src" / "main.py", "print('x')\n")
    skill(proj, "commit-style", "Write commit subjects in the imperative mood.")
    skill(proj, "build-widget", "Run the generator in src/main.py then check it.")
    skill(proj, "broken", "x", desc="")
    return proj


def make_overlay(tmp_path):
    ov = tmp_path / "ov"
    write(ov / O.MARKER, 'name = "ov"\nformat = 1\n')
    return ov


def test_portable_and_project_skills_are_told_apart(tmp_path):
    a = A.run_audit(str(make_project(tmp_path)))
    by = {s.name: s for s in a.skills}
    assert by["commit-style"].portable
    assert not by["build-widget"].portable and "src/main.py" in by["build-widget"].why
    assert by["broken"].status == "fix"
    assert by["build-widget"].status == "keep"
    assert by["commit-style"].status == "no-overlay"


def test_no_overlay_gives_setup_steps_and_changes_nothing(tmp_path, capsys):
    proj = make_project(tmp_path)
    before = sorted(os.listdir(str(proj)))
    rc, out, _ = cli(capsys, "audit", proj)
    assert rc == 0
    assert "Overlay setup" in out and "overlay init" in out and "commit-style" in out
    assert sorted(os.listdir(str(proj))) == before
    assert not os.path.exists(str(tmp_path / "my-overlay"))


def test_with_overlay_it_proposes_but_does_not_copy(tmp_path, capsys):
    proj, ov = make_project(tmp_path), make_overlay(tmp_path)
    rc, out, _ = cli(capsys, "audit", proj, "--overlay", ov)
    assert rc == 0 and "proposed: copy into your overlay" in out
    assert not os.path.exists(str(ov / "plugins"))


def test_apply_refuses_without_a_terminal(tmp_path, capsys):
    proj, ov = make_project(tmp_path), make_overlay(tmp_path)
    rc, _out, err = cli(capsys, "audit", proj, "--overlay", ov, "--apply")
    assert rc == 2 and "terminal" in err
    assert not os.path.exists(str(ov / "plugins"))


def test_apply_copies_portable_skills_only_and_keeps_originals(tmp_path, capsys, monkeypatch):
    proj, ov = make_project(tmp_path), make_overlay(tmp_path)
    monkeypatch.setattr(C, "require_tty", lambda word, prompt=None, **k: None)
    rc, out, _ = cli(capsys, "audit", proj, "--overlay", ov, "--apply")
    assert rc == 0
    assert (ov / "plugins" / "overlay" / "skills" / "commit-style" / "SKILL.md").is_file()
    assert not (ov / "plugins" / "overlay" / "skills" / "build-widget").exists()
    assert not (ov / "plugins" / "overlay" / "skills" / "broken").exists()
    assert (proj / ".claude" / "skills" / "commit-style" / "SKILL.md").is_file()


def test_apply_never_overwrites_a_different_skill(tmp_path, capsys, monkeypatch):
    proj, ov = make_project(tmp_path), make_overlay(tmp_path)
    write(ov / "plugins" / "overlay" / "skills" / "commit-style" / "SKILL.md", "mine\n")
    monkeypatch.setattr(C, "require_tty", lambda word, prompt=None, **k: None)
    a = A.run_audit(str(proj), str(ov))
    assert {s.name: s.status for s in a.skills}["commit-style"] == "differs"
    cli(capsys, "audit", proj, "--overlay", ov, "--apply")
    assert (ov / "plugins" / "overlay" / "skills" / "commit-style" / "SKILL.md").read_text() == "mine\n"


def test_icm_layout_is_recognised_and_gaps_reported(tmp_path):
    proj = tmp_path / "pipeline"
    write(proj / "CLAUDE.md", "# Map\n\n| Task | Go to | Read |\n|---|---|---|\n| Draft | /01-draft | CONTEXT.md |\n"
                              "| Edit | /02-edit | CONTEXT.md |\n")
    write(proj / "01-draft" / "CONTEXT.md", "Drafting.\n")
    write(proj / "02-edit" / "notes.md", "x\n")
    a = A.run_audit(str(proj))
    assert a.icm["looks_icm"] and a.icm["routing_table"]
    assert any("02-edit" in n for n in a.layout_notes)


def test_long_claude_md_is_flagged(tmp_path):
    proj = tmp_path / "p"
    write(proj / "CLAUDE.md", "\n".join("line %d" % i for i in range(80)))
    assert any("80 lines" in n for n in A.run_audit(str(proj)).layout_notes)


def test_secret_looking_files_and_links_are_never_read(tmp_path):
    proj = tmp_path / "p"
    write(proj / ".env", "KEY=value\n")
    assert A._read(str(proj / ".env")) is None
    write(proj / "api-secrets.md", "x")
    assert A._read(str(proj / "api-secrets.md")) is None


def test_html_report_is_a_report_page_with_a_verdict_per_proposal(tmp_path, capsys):
    proj = make_project(tmp_path)
    out_file = tmp_path / "report.html"
    rc, out, _ = cli(capsys, "audit", proj, "--report", out_file)
    assert rc == 0
    page = out_file.read_text(encoding="utf-8")
    assert "<title>Audit: widgets</title>" in page
    assert 'id="skill-commit-style" data-ask="Move|Keep here|Talk first"' in page
    assert 'id="skill-build-widget" data-ask' not in page


def test_overlay_directory_is_refused(tmp_path, capsys):
    ov = make_overlay(tmp_path)
    rc, _out, err = cli(capsys, "audit", ov)
    assert rc == 2 and "is an overlay" in err


def test_public_overlay_is_refused_on_apply(tmp_path, capsys, monkeypatch):
    proj, ov = make_project(tmp_path), make_overlay(tmp_path)
    monkeypatch.setattr(O, "repo_top", lambda f: str(ov))
    monkeypatch.setattr(O, "visibility_report", lambda root, extra=(): ([], ["x is public."], [], []))
    monkeypatch.setattr(C, "require_tty", lambda word, prompt=None, **k: None)
    rc, _out, err = cli(capsys, "audit", proj, "--overlay", ov, "--apply")
    assert rc == 2 and "public" in err
    assert not os.path.exists(str(ov / "plugins"))


def test_drift_hook_point_is_optional(tmp_path):
    proj, ov = make_project(tmp_path), make_overlay(tmp_path)
    assert A.run_audit(str(proj), str(ov)).drift == []
