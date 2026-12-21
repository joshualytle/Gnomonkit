"""A job waiting in the heavy-job queue stays in line (#1002).

Two ways a waiting job used to vanish with "no longer in the queue": a state file that existed but could not be
read for a moment (a sharing violation, a half-read) was taken for an empty queue and saved over the real one; and
whatever else emptied the state left the waiter nothing to do but exit. Now an unreadable state is never saved,
a waiter whose record is gone with no logged removal puts itself back in line, and one whose removal was logged
says what removed it. A fake clock and a fake game probe; no window, nothing real is run. Names are made up.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, CORE / "hooks", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _gamemode as G  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
PLAYING = {"on": True, "source": "full screen: examplegame", "total": 64 * GB}
OFF = {"on": False, "source": ""}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return tmp_path / "gk"


class Clock:
    """time as the queue reads it: time() is the fake clock, the rest is real (the lock's own short waits)."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


def qcfg(**kw):
    game = G.defaults()
    game.update(heavy_slots=0, window_alone=True)
    base = {"floor": 4 * GB, "heavy_slots": 2, "estimates": {"emulator": 4 * GB}, "default_est": 2 * GB,
            "poll": 15.0, "settle": 0.0, "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 0.0,
            "max_wait": 0.0, "game": game}
    base.update(kw)
    return base


def window_job(label="example emulator drive"):
    return Q.enqueue(Q.new_job(label, 4 * GB, "emulator", False, False, 0, cmd=["example-emulator"],
                               cwd="/work/example", window=True), now=NOW)


FAKES = {"free_fn": lambda: 60 * GB, "plan_fn": dict, "watch_fn": lambda: "",
         "desk_fn": lambda cfg: Q.H.route("off")}


def _wipe():
    """What a reset does to the state file: an empty queue whose counter starts again."""
    C.atomic_write(Q.state_path(), json.dumps({"v": 1, "seq": 0, "jobs": []}))


def test_a_held_window_job_survives_a_reset_and_starts_when_play_ends(monkeypatch):
    clock = Clock(NOW)
    monkeypatch.setattr(Q, "time", clock)
    j = window_job()
    game = {"now": PLAYING}
    polls = []

    def sleep(s):
        clock.now += 3 * 3600 / 40           # 40 polls span three hours: past the lease and every wait limit
        polls.append(clock.now)
        if len(polls) == 10:
            _wipe()
        if len(polls) == 40:
            game["now"] = OFF

    started = Q.wait_for_turn(j, qcfg(), out=open(os.devnull, "w"), sleep=sleep,
                              game_fn=lambda: game["now"], **FAKES)
    assert started["state"] == "running" and started["label"] == j["label"]
    assert len(polls) == 40                  # it waited all through play, and started only once play ended
    assert started["id"] == j["id"]          # back in line under its own number
    assert started["asked"] == j["asked"]    # and its own place


def test_a_waiter_whose_record_is_gone_goes_back_in_line_and_says_so():
    import io
    j = window_job()
    _wipe()
    out = io.StringIO()
    with pytest.raises(Q.Vanished):
        Q.try_start(j["id"], qcfg(), now=NOW + 1, game_fn=lambda: PLAYING, **FAKES)
    got = Q.requeue(j, now=NOW + 2, out=out)
    assert got["id"] == j["id"] and [x["id"] for x in Q.load()["jobs"]] == [j["id"]]
    assert "back in line" in out.getvalue() and "#%s" % j["id"] in out.getvalue()


def test_requeue_keeps_its_own_number_while_new_jobs_take_fresh_ones():
    j = window_job()
    _wipe()
    other = Q.enqueue(Q.new_job("another example job", 2 * GB, "test", False, False, 0, cmd=["x"],
                                cwd="/work/example"), now=NOW + 1)
    assert other["id"] == j["id"] + 1                              # the counter outlived the wipe
    got = Q.requeue(dict(j), now=NOW + 2, out=open(os.devnull, "w"))
    assert got["id"] == j["id"] and sorted(x["id"] for x in Q.load()["jobs"]) == [j["id"], other["id"]]


def test_requeue_takes_a_new_number_when_its_own_is_taken():
    j = window_job()
    with Q.Lock():
        state = Q.load()
        state["jobs"][0]["asked"] = NOW + 30            # another entry holds the number (a record from elsewhere)
        Q.save(state)
    got = Q.requeue(dict(j), now=NOW + 2, out=open(os.devnull, "w"))
    assert got["id"] != j["id"] and len(Q.load()["jobs"]) == 2


def test_a_removal_that_was_logged_is_named_in_the_exit_message():
    j = window_job()
    with Q.Lock():
        state = Q.load()
        state["jobs"] = []
        Q.save(state)
    Q.log_finished(dict(j, state="waiting"), None, Q.CANCELLED_BY % "an-example-session", NOW + 1)
    with pytest.raises(C.CommandError) as e:
        Q.try_start(j["id"], qcfg(), now=NOW + 2, game_fn=lambda: PLAYING, **FAKES)
    assert not isinstance(e.value, Q.Vanished)
    assert "cancelled (by an-example-session)" in str(e.value)


def test_a_state_file_that_cannot_be_read_is_never_saved_over(monkeypatch):
    j = window_job()
    before = open(Q.state_path(), encoding="utf-8").read()
    real_open = open

    def refusing(path, *a, **kw):
        if os.path.abspath(str(path)) == os.path.abspath(Q.state_path()) and not (a and "w" in a[0]):
            raise PermissionError(32, "The process cannot access the file because it is being used")
        return real_open(path, *a, **kw)

    monkeypatch.setattr("builtins.open", refusing)
    monkeypatch.setattr(Q, "LOAD_TRIES", 2)
    state = Q.load()
    assert state.get(Q.UNREAD)
    with pytest.raises(Q.StateUnreadable):
        Q.save(state)
    started, reason, _ = Q.try_start(j["id"], qcfg(), now=NOW + 1, game_fn=lambda: OFF, **FAKES)
    assert not started and "cannot be read" in reason
    monkeypatch.setattr("builtins.open", real_open)
    assert open(Q.state_path(), encoding="utf-8").read() == before     # the real queue is untouched


def test_a_state_file_that_is_corrupt_is_kept_aside_and_the_queue_goes_on(monkeypatch):
    window_job()
    with open(Q.state_path(), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    monkeypatch.setattr(Q, "LOAD_TRIES", 2)
    with Q.Lock():                           # only a caller holding the lock moves a corrupt file aside
        state = Q.load()
        assert state["jobs"] == [] and not state.get(Q.UNREAD)
        aside = [n for n in os.listdir(Q.folder()) if n.startswith("state.json.bad-")]
        assert len(aside) == 1
        Q.save(state)                        # a corrupt file is replaced; its copy stays for whoever looks


def test_a_missing_state_file_is_an_empty_queue():
    state = Q.load()
    assert state == {"v": Q.STATE_V, "seq": 0, "jobs": []}
    Q.save(state)


def test_a_run_whose_number_was_reused_never_releases_the_other_job_and_is_still_logged():
    mine = window_job("an example test run")
    with Q.Lock():
        state = Q.load()
        state["jobs"][0].update(state="running", started=NOW + 5)
        mine = dict(state["jobs"][0])
        Q.save(state)
    _wipe()
    os.remove(Q.seq_path())              # as a version without the counter file left it: the number repeats
    other = Q.enqueue(Q.new_job("another example emulator", 4 * GB, "emulator", False, False, 0, cmd=["y"],
                                cwd="/work/example", window=True), now=NOW + 60)
    assert other["id"] == mine["id"]
    assert Q.release(mine["id"], rc=0, quiet=True, record=mine, now=NOW + 90)
    assert [j["label"] for j in Q.load()["jobs"]] == ["another example emulator"]   # still in line
    last = Q.read_log()[-1]
    assert last["label"] == "an example test run" and last["outcome"] == "ok"


def test_an_elevated_queue_mends_its_folder_and_files_once_per_process(monkeypatch):
    folders, files = [], []
    window_job()                                                   # a state, a counter, a lock from before
    monkeypatch.setattr(Q, "_ELEVATED", [True])
    monkeypatch.setattr(Q, "_MENDED", [])
    monkeypatch.setattr(Q, "grant_folder", lambda p: folders.append(p) or True)
    monkeypatch.setattr(Q, "give_to_user", lambda p: files.append(os.path.basename(p)) or True)
    window_job("another example job")
    Q.load()
    assert folders == [Q.folder()]                                 # once, before anything is written
    assert {"state.json", "seq", "lock"} <= set(files) and len(files) == len(set(files))


def test_a_normal_queue_leaves_access_alone(monkeypatch):
    called = []
    monkeypatch.setattr(Q, "_ELEVATED", [False])
    monkeypatch.setattr(Q, "_MENDED", [])
    monkeypatch.setattr(Q, "grant_folder", lambda p: called.append(p) or True)
    monkeypatch.setattr(Q, "give_to_user", lambda p: called.append(p) or True)
    window_job()
    Q.load()
    assert called == []


@pytest.mark.skipif(os.name != "nt", reason="file owners are a Windows matter here")
def test_give_to_user_grants_the_user_a_real_file_and_keeps_it_readable(tmp_path):
    import subprocess
    folder = tmp_path / "owner-only"
    os.mkdir(folder, 0o700)                        # SYSTEM, Administrators, OWNER RIGHTS, as the queue's folder
    p = folder / "example.json"
    p.write_text("{}", encoding="utf-8")
    assert Q.give_to_user(str(p)) is True
    assert p.read_text(encoding="utf-8") == "{}"   # still readable (re-owning it would lock it)
    acl = subprocess.run(["icacls", str(p)], capture_output=True, text=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    assert "OWNER RIGHTS:(IO)" not in acl
    assert os.environ.get("USERNAME", "") and os.environ["USERNAME"].lower() in acl.lower()


# ---- review 1 (#1002): the grant never follows a link, a newer state is never wiped, numbers are never reused,
# an unreadable state ends a wait with a clear error ----------------------------------------------------------
def _icacls(p):
    import subprocess
    return subprocess.run(["icacls", str(p)], capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def _explicit_user_entry(p):
    """Whether icacls lists an entry of its own (not inherited) for the user running the test."""
    me = "\\" + os.environ.get("USERNAME", "").lower() + ":"     # an entry reads DOMAIN\\user:(rights)
    return any(me in ln.lower() and "(I)" not in ln for ln in _icacls(p).splitlines())


WIN = pytest.mark.skipif(os.name != "nt", reason="file security is a Windows matter here")


@WIN
def test_the_grant_refuses_a_path_through_a_junction(tmp_path):
    import _winapi
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "state.json").write_text("{}", encoding="utf-8")
    link = tmp_path / "queue-link"
    _winapi.CreateJunction(str(target), str(link))
    assert Q.give_to_user(str(link / "state.json")) is False
    assert not _explicit_user_entry(target / "state.json")       # the file behind the junction is untouched


@WIN
def test_the_grant_refuses_a_symbolic_link(tmp_path):
    target = tmp_path / "protected.json"
    target.write_text("{}", encoding="utf-8")
    folder = tmp_path / "queue"
    folder.mkdir()
    try:
        os.symlink(str(target), str(folder / "state.json"))
    except OSError:
        pytest.skip("creating a symbolic link needs Developer Mode or elevation here")
    assert Q.give_to_user(str(folder / "state.json")) is False
    assert not _explicit_user_entry(target)


@WIN
def test_the_grant_refuses_a_hard_link(tmp_path):
    target = tmp_path / "protected.json"
    target.write_text("{}", encoding="utf-8")
    folder = tmp_path / "queue"
    folder.mkdir()
    os.link(str(target), str(folder / "state.json"))
    assert Q.give_to_user(str(folder / "state.json")) is False
    assert not _explicit_user_entry(target)


def test_the_grant_goes_only_to_an_account_that_owns_the_folder():
    assert Q.grantee_ok("S-1-5-21-1000000001-1000000002-1000000003-1001")
    for sid in ("S-1-5-18", "S-1-5-32-544", "S-1-5-80-0", "S-1-1-0", "S-1-5-11", ""):
        assert not Q.grantee_ok(sid)                               # SYSTEM, Administrators, a service, everyone


def test_a_state_file_from_a_newer_version_is_never_moved_aside_or_saved_over():
    newer = {"v": Q.STATE_V + 1, "seq": 7, "jobs": [{"id": 7, "state": "waiting"}]}
    C.atomic_write(Q.state_path(), json.dumps(newer))
    with Q.Lock():
        state = Q.load()
        assert state.get(Q.UNREAD) and "newer" in state[Q.UNREAD]
        with pytest.raises(Q.StateUnreadable):
            Q.save(state)
    assert json.load(open(Q.state_path(), encoding="utf-8")) == newer
    assert not [n for n in os.listdir(Q.folder()) if ".bad-" in n]


def test_a_parseable_state_of_the_wrong_shape_is_never_moved_aside(monkeypatch):
    monkeypatch.setattr(Q, "LOAD_TRIES", 2)
    C.atomic_write(Q.state_path(), json.dumps({"v": Q.STATE_V, "jobs": "not a list"}))
    with Q.Lock():
        assert Q.load().get(Q.UNREAD)
    assert not [n for n in os.listdir(Q.folder()) if ".bad-" in n]


def test_a_corrupt_state_read_without_the_lock_is_left_in_place(monkeypatch):
    monkeypatch.setattr(Q, "LOAD_TRIES", 2)
    window_job()
    with open(Q.state_path(), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert Q.load().get(Q.UNREAD)                                  # no lock: nothing is moved
    assert os.path.exists(Q.state_path())
    assert not [n for n in os.listdir(Q.folder()) if ".bad-" in n]


def test_numbers_are_never_reused_after_the_state_is_wiped():
    ids = [window_job("example job %d" % i)["id"] for i in range(3)]
    _wipe()
    after = window_job("example job after the wipe")["id"]
    assert after > max(ids)


def test_numbers_are_never_reused_when_the_state_and_counter_are_both_gone():
    ids = [window_job("example job %d" % i)["id"] for i in range(2)]
    with Q.Lock():
        state = Q.load()
        state["jobs"][0].update(state="running", started=NOW + 1)
        Q.save(state)
    Q.release(ids[0], rc=0, record=dict(Q.load()["jobs"][0]), now=NOW + 2)      # in the log now
    os.remove(Q.state_path())
    os.remove(Q.seq_path())
    assert window_job("example job after both went")["id"] > ids[0]    # the log keeps every number it ran


def test_a_record_with_an_asked_time_never_releases_an_entry_without_one():
    j = window_job()
    with Q.Lock():
        state = Q.load()
        del state["jobs"][0]["asked"]
        Q.save(state)
    assert Q.release(j["id"], quiet=True, record=dict(j)) is False
    assert [x["id"] for x in Q.load()["jobs"]] == [j["id"]]


def test_a_wait_on_a_state_that_stays_unreadable_ends_with_a_clear_error(monkeypatch):
    clock = Clock(NOW)
    monkeypatch.setattr(Q, "time", clock)
    monkeypatch.setattr(Q, "LOAD_TRIES", 1)
    j = window_job()
    monkeypatch.setattr(Q, "load", lambda: dict(Q._fresh(), **{Q.UNREAD: "[Errno 13] Permission denied"}))
    reasons = []

    def sleep(s):
        clock.now += 60

    import io
    out = io.StringIO()
    with pytest.raises(Q.StateUnreadable) as e:
        Q.wait_for_turn(j, qcfg(poll=60.0), out=out, sleep=sleep, game_fn=lambda: OFF, **FAKES)
    msg = str(e.value)
    assert "state.json" in msg and "Permission denied" in msg and "elevated" in msg
    assert "Permission denied" in out.getvalue()                   # the waiting line names the error too
    assert clock.now - NOW >= Q.UNREAD_GIVE_UP_S


def test_a_lock_file_that_cannot_be_opened_is_a_queue_error_not_a_traceback(monkeypatch):
    real_open = open
    lock = os.path.join(Q.folder(), "lock")

    def refusing(path, *a, **kw):
        if os.path.abspath(str(path)) == os.path.abspath(lock):
            raise PermissionError(13, "Permission denied")
        return real_open(path, *a, **kw)

    monkeypatch.setattr("builtins.open", refusing)
    with pytest.raises(C.CommandError) as e:
        with Q.Lock():
            pass
    assert "lock" in str(e.value) and "Permission denied" in str(e.value)


def test_readers_say_the_state_cannot_be_read_instead_of_acting_on_an_empty_queue(monkeypatch):
    j = window_job()
    monkeypatch.setattr(Q, "load", lambda: dict(Q._fresh(), **{Q.UNREAD: "[Errno 13] Permission denied"}))
    snap = Q.snapshot(now=NOW + 1)
    assert snap.get("unreadable") and "Permission denied" in snap["unreadable"]
    with pytest.raises(Q.StateUnreadable):
        Q.cancel_job(j["id"], "an-example-session", "/work/example", store={})


@WIN
def test_an_elevated_queue_grants_the_owner_of_its_folder_once_and_new_files_inherit_it(monkeypatch):
    monkeypatch.setattr(Q, "_ELEVATED", [True])
    monkeypatch.setattr(Q, "_MENDED", [])
    os.makedirs(Q.folder(), 0o700, exist_ok=True)                  # owner-only, as Python makes it
    window_job()                                                   # takes the lock: the folder is mended
    acl = _icacls(Q.folder())
    me = os.environ.get("USERNAME", "").lower()
    assert any(me in ln.lower() and "(OI)(CI)" in ln and "(I)" not in ln for ln in acl.splitlines())
    fresh = os.path.join(Q.folder(), "example-new.json")
    with open(fresh, "w", encoding="utf-8") as fh:
        fh.write("{}")
    assert any(me in ln.lower() and "(I)" in ln for ln in _icacls(fresh).splitlines())   # inherited at creation
    assert Q.load()["jobs"]
