"""gnomonkit export agents-md. Synthetic skills only, built in pytest's tmp_path."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins", "core"))

import gnomonkit  # noqa: E402
from gnomonkit_cmds import export  # noqa: E402


def make_skill(folder, name, desc, body):
    d = folder / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: %s\ndescription: %s\n---\n\n%s\n" % (name, desc, body), encoding="utf-8")


@pytest.fixture
def skills(tmp_path):
    f = tmp_path / "skills"
    make_skill(f, "zeta-rule", "Activates when zeta happens.", "# Zeta\n\nDo the zeta thing.")
    make_skill(f, "alpha-rule", "Activates when alpha happens.",
               "> Full trigger text: long preamble.\n\n# Alpha\n\nDo the alpha thing.\n\n## Detail\n\nMore.")
    return f


def cli(capsys, *argv):
    rc = gnomonkit.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def run(capsys, skills, *extra):
    # the real core skills are always included too; tests look only at the synthetic ones
    return cli(capsys, "export", "agents-md", "--from", str(skills), *extra)


def test_parse_skill_reads_frontmatter_and_body():
    meta, body = export.parse_skill("---\nname: x\ndescription: \"When y.\"\n---\n\nText\n")
    assert meta == {"name": "x", "description": "When y."}
    assert body == "Text\n"


def test_parse_skill_without_frontmatter_keeps_all_text():
    assert export.parse_skill("Just text\n") == ({}, "Just text\n")


def test_summary_lists_names_and_descriptions_sorted(skills):
    block = export.build_block(export.load_skills([str(skills)]))
    assert block.startswith(export.BEGIN) and block.rstrip().endswith(export.END)
    assert block.index("### alpha-rule") < block.index("### zeta-rule")
    assert "Activates when alpha happens." in block
    assert "Do the alpha thing" not in block


def test_full_includes_bodies_drops_trigger_quote_and_demotes_headings(skills):
    block = export.build_block(export.load_skills([str(skills)]), full=True)
    assert "Do the alpha thing." in block
    assert "long preamble" not in block
    assert "\n#### Alpha" in block and "\n##### Detail" in block


def test_first_folder_wins_for_a_duplicate_name(tmp_path, skills):
    other = tmp_path / "other"
    make_skill(other, "alpha-rule", "Overridden.", "x")
    got = dict((n, d) for n, d, _ in export.load_skills([str(skills), str(other)]))
    assert got["alpha-rule"] == "Activates when alpha happens."


def test_writes_new_file_and_core_skills_are_included(tmp_path, skills, capsys):
    out = tmp_path / "AGENTS.md"
    rc, text, _ = run(capsys, skills, "--out", str(out))
    assert rc == 0 and "wrote" in text
    content = out.read_text(encoding="utf-8")
    assert "### zeta-rule" in content and "### verify-before-asserting" in content


def test_rerun_keeps_hand_written_text_and_replaces_only_the_block(tmp_path, skills, capsys):
    out = tmp_path / "AGENTS.md"
    out.write_text("# Mine\n\nHand rule.\n", encoding="utf-8")
    run(capsys, skills, "--out", str(out))
    make_skill(skills, "new-rule", "Activates when new.", "b")
    out.write_text(out.read_text(encoding="utf-8") + "\nTrailing hand text.\n", encoding="utf-8")
    run(capsys, skills, "--out", str(out))
    content = out.read_text(encoding="utf-8")
    assert content.startswith("# Mine\n\nHand rule.\n")
    assert content.rstrip().endswith("Trailing hand text.")
    assert "### new-rule" in content
    assert content.count("gnomonkit:begin") == 1 and content.count("gnomonkit:end") == 1


def test_second_run_changes_nothing(tmp_path, skills, capsys):
    out = tmp_path / "AGENTS.md"
    run(capsys, skills, "--out", str(out))
    before = out.read_bytes()
    rc, text, _ = run(capsys, skills, "--out", str(out))
    assert rc == 0 and "already up to date" in text and out.read_bytes() == before


def test_check_reports_stale_without_writing(tmp_path, skills, capsys):
    out = tmp_path / "AGENTS.md"
    rc, text, _ = run(capsys, skills, "--out", str(out), "--check")
    assert rc == 1 and "out of date" in text and not out.exists()
    run(capsys, skills, "--out", str(out))
    rc, text, _ = run(capsys, skills, "--out", str(out), "--check")
    assert rc == 0 and "up to date" in text


def test_stdout_prints_block_and_writes_nothing(tmp_path, skills, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rc, text, _ = run(capsys, skills, "--stdout")
    assert rc == 0 and text.startswith(export.BEGIN) and not (tmp_path / "AGENTS.md").exists()


def test_missing_source_folder_is_refused(tmp_path, capsys):
    rc, _, err = cli(capsys, "export", "agents-md", "--from", str(tmp_path / "nope"), "--stdout")
    assert rc == 2 and "not a folder of skills" in err


def test_crlf_file_is_merged_without_duplicating_the_block(tmp_path, skills, capsys):
    out = tmp_path / "AGENTS.md"
    run(capsys, skills, "--out", str(out))
    out.write_bytes(out.read_bytes().replace(b"\n", b"\r\n"))
    run(capsys, skills, "--out", str(out))
    assert out.read_text(encoding="utf-8").count("gnomonkit:begin") == 1
