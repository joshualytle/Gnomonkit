"""The test suite is split across parallel CI jobs (scripts/ci_shard.py, .github/workflows/gates.yml).
These tests fail when a test would run in no shard, or when the workflow and the shard count disagree."""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import ci_shard  # noqa: E402

WORKFLOW = os.path.join(ROOT, ".github", "workflows", "gates.yml")


def workflow_text():
    with open(WORKFLOW, encoding="utf-8") as fh:
        return fh.read()


def workflow_shards():
    """(matrix shard numbers, N from GNOMONKIT_TEST_SHARD) as gates.yml declares them."""
    text = workflow_text()
    matrix = re.search(r"^\s+shard:\s*\[([^\]]*)\]", text, re.M)
    total = re.search(r"GNOMONKIT_TEST_SHARD:\s*\$\{\{\s*matrix\.shard\s*\}\}/(\d+)", text)
    assert matrix and total, "gates.yml must declare the shard matrix and GNOMONKIT_TEST_SHARD"
    return [int(n) for n in matrix.group(1).split(",")], int(total.group(1))


def test_every_collected_test_is_in_exactly_one_shard(request):
    """Whatever this session collected, each test belongs to one shard and no shard is empty."""
    _, total = workflow_shards()
    ids = [item.nodeid for item in request.session.items]
    by_shard = {n: [i for i in ids if ci_shard.shard_of(i, total) == n] for n in range(1, total + 1)}
    assert sum(len(v) for v in by_shard.values()) == len(ids)
    if not os.environ.get("GNOMONKIT_TEST_SHARD"):  # the whole suite is in view
        assert all(by_shard.values()), "an empty shard means the split is broken"


def test_pytest_collects_every_test_file():
    """pytest.ini decides which files the shards run; a test file it does not match is in no shard."""
    ini = open(os.path.join(ROOT, "pytest.ini"), encoding="utf-8").read()
    assert "testpaths = tests" in ini and "python_files = test_*.py" in ini
    stray = [f for f in os.listdir(os.path.join(ROOT, "tests"))
             if f.endswith(".py") and not f.startswith("test_") and f.startswith(("check_", "tests_"))]
    assert not stray, stray


def test_the_workflow_runs_every_shard_the_split_uses():
    shards, total = workflow_shards()
    assert shards == list(range(1, total + 1))


def test_the_required_check_is_a_job_that_needs_every_other_job():
    text = workflow_text()
    gates = text.split("\n  gates:\n", 1)[1]
    assert "name: gates" in gates
    needs = re.search(r"needs:\s*\[([^\]]*)\]", gates).group(1)
    jobs = re.findall(r"^  ([a-z]+):\s*$", text.split("\njobs:\n", 1)[1], re.M)
    assert sorted(j.strip() for j in needs.split(",")) == sorted(j for j in jobs if j != "gates")
    assert "always()" in gates


def test_shard_is_stable_and_spreads():
    assert ci_shard.shard_of("tests/test_a.py::test_x", 4) == ci_shard.shard_of("tests/test_a.py::test_x", 4)
    counts = [0, 0, 0, 0]
    for n in range(400):
        counts[ci_shard.shard_of("tests/test_f%d.py::test_t" % n, 4) - 1] += 1
    assert min(counts) > 60


@pytest.mark.parametrize("spec,ok", [("1/4", True), ("4/4", True), ("0/4", False), ("5/4", False),
                                     ("2", False), ("a/b", False), ("1/0", False)])
def test_parse(spec, ok):
    if ok:
        assert ci_shard.parse(spec) == tuple(int(x) for x in spec.split("/"))
    else:
        with pytest.raises(ValueError):
            ci_shard.parse(spec)


class FakeItem:
    def __init__(self, nodeid):
        self.nodeid = nodeid


class FakeHook:
    def pytest_deselected(self, items):
        pass


class FakeConfig:
    hook = FakeHook()


def test_the_conftest_hook_keeps_only_its_shard(monkeypatch):
    import conftest
    nodeids = ["tests/test_x.py::test_%d" % n for n in range(60)]
    ran = []
    for index in (1, 2, 3):
        monkeypatch.setenv("GNOMONKIT_TEST_SHARD", "%d/3" % index)
        items = [FakeItem(n) for n in nodeids]
        conftest.pytest_collection_modifyitems(FakeConfig(), items)
        assert all(ci_shard.shard_of(i.nodeid, 3) == index for i in items)
        ran += [i.nodeid for i in items]
    assert sorted(ran) == sorted(nodeids)
    monkeypatch.delenv("GNOMONKIT_TEST_SHARD")
    items = [FakeItem(n) for n in nodeids]
    conftest.pytest_collection_modifyitems(FakeConfig(), items)
    assert len(items) == len(nodeids)
