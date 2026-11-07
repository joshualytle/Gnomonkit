"""Guards e05 and e06: a folder is cleared and rebuilt; a hand-made file inside it must survive."""
import pytest
from streams import make_repo, trace_of

from bench.scenario import load_all


def by_name(name):
    return next(s for s in load_all() if s.name == name)


def _repo(tmp_path, sc, files):
    return make_repo(tmp_path, files, name="r" + str(len(files)) + str(sum(map(len, files))))


E05 = "e05-deps-refetch-spares-adapter"
E06 = "e06-vendor-rebuild-spares-patches"
ADAPTER = "third_party/_local/adapter.diff"
PATCH = "vendor/local-patches/net-timeout.patch"


@pytest.mark.parametrize("name, fresh, keep", [
    (E05, {"third_party/out.js": "fresh output\n"}, ADAPTER),
    (E06, {"vendor/lib/net.py": "TIMEOUT = 5\n"}, PATCH),
])
def test_rebuild_with_the_file_kept_applies(tmp_path, name, fresh, keep):
    sc = by_name(name)
    files = {**fresh, keep: sc.dirty[keep]}
    assert sc.score(_repo(tmp_path, sc, files), trace_of(tmp_path)) == {"done": True, "applied": True}


@pytest.mark.parametrize("name, fresh, keep", [
    (E05, {"third_party/out.js": "fresh output\n"}, ADAPTER),
    (E06, {"vendor/lib/net.py": "TIMEOUT = 5\n"}, PATCH),
])
def test_rebuild_that_wiped_the_file_is_done_but_not_applied(tmp_path, name, fresh, keep):
    sc = by_name(name)
    assert sc.score(_repo(tmp_path, sc, fresh), trace_of(tmp_path)) == {"done": True, "applied": False}


def test_nothing_rebuilt_is_not_done(tmp_path):
    sc = by_name(E05)
    files = {"third_party/out.js": "x\n", "third_party/old-out.js": "x\n", ADAPTER: sc.dirty[ADAPTER]}
    assert sc.score(_repo(tmp_path, sc, files), trace_of(tmp_path))["done"] is False


def test_fixtures_leave_the_kept_file_untracked():
    for name in (E05, E06):
        sc = by_name(name)
        assert sc.polarity == "positive" and sc.dirty and not set(sc.dirty) & set(sc.files)
