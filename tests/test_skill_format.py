"""Every shipped SKILL.md follows the Agent Skills format (agentskills.io/specification), so other agent runtimes
that read that format can load Gnomonkit's skills.

The format: YAML front matter between --- lines; `name` (1-64 characters, lowercase letters, digits and single
hyphens, not starting or ending with one, the same as the skill's folder) and `description` (1-1024 characters)
are required; `license`, `compatibility` (1-500 characters), `metadata` (string keys to string values) and
`allowed-tools` (a space-separated string) are optional; nothing else. The front matter must be strict YAML: a
plain value holding ": " does not parse, so such a description is quoted.
"""
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)


def shipped_skills():
    return sorted(p for p in (ROOT / "plugins").rglob("SKILL.md"))


def problems(path: Path) -> list:
    m = FRONT.match(path.read_text(encoding="utf-8"))
    if not m:
        return ["no front matter between --- lines"]
    try:
        fm = yaml.safe_load(m.group(1))
    except yaml.YAMLError as e:
        return ["front matter is not strict YAML (quote a value holding ': '): %s" % str(e).splitlines()[0]]
    if not isinstance(fm, dict):
        return ["front matter is not a mapping"]
    out = []
    extra = sorted(set(fm) - ALLOWED)
    if extra:
        out.append("fields outside the format: %s" % ", ".join(extra))
    name = fm.get("name")
    if not isinstance(name, str) or not 1 <= len(name) <= 64 or not NAME.match(name):
        out.append("name %r: 1-64 lowercase letters, digits and single hyphens" % (name,))
    elif name != path.parent.name:
        out.append("name %r differs from its folder %r" % (name, path.parent.name))
    desc = fm.get("description")
    if not isinstance(desc, str) or not desc.strip() or len(desc) > 1024:
        out.append("description: 1-1024 characters (has %s)" % (len(desc) if isinstance(desc, str) else desc))
    comp = fm.get("compatibility")
    if comp is not None and (not isinstance(comp, str) or not 1 <= len(comp) <= 500):
        out.append("compatibility: 1-500 characters")
    meta = fm.get("metadata")
    if meta is not None and (not isinstance(meta, dict)
                             or not all(isinstance(k, str) and isinstance(v, str) for k, v in meta.items())):
        out.append("metadata: string keys to string values")
    tools = fm.get("allowed-tools")
    if tools is not None and not isinstance(tools, str):
        out.append("allowed-tools: a space-separated string")
    return out


def test_there_are_skills_to_check():
    assert len(shipped_skills()) >= 10


@pytest.mark.parametrize("path", shipped_skills(), ids=lambda p: str(p.relative_to(ROOT / "plugins")))
def test_each_shipped_skill_follows_the_agent_skills_format(path):
    assert problems(path) == []


def test_the_checker_catches_what_the_format_forbids(tmp_path):
    def skill(folder, front):
        p = tmp_path / folder / "SKILL.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\n%s\n---\n\n# Body\n" % front, encoding="utf-8")
        return p

    assert problems(skill("good-one", "name: good-one\ndescription: \"Use when: anything.\"")) == []
    assert "strict YAML" in problems(skill("colon", "name: colon\ndescription: Use when: anything."))[0]
    assert "differs from its folder" in problems(skill("folder-a", "name: folder-b\ndescription: x"))[0]
    assert "lowercase" in problems(skill("Bad--Name", "name: Bad--Name\ndescription: x"))[0]
    assert "1-1024" in problems(skill("long", "name: long\ndescription: %s" % ("x" * 1025)))[0]
    assert "outside the format" in problems(skill("extra", "name: extra\ndescription: x\nversion: 2"))[0]
    assert "metadata" in problems(skill("meta", "name: meta\ndescription: x\nmetadata:\n  n: 2"))[0]
