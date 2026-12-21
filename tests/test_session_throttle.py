"""The game throttle covers agent sessions' own processes (#936): language servers, helpers and tools started
outside the queue drop to low priority and keep off the game's cores during play, and go back after.

A fake machine (Ops) stands in for the process list, priorities and affinities: no test changes a real process.
Process names and pids are made up.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from gnomonkit_cmds import _sessthrottle as S  # noqa: E402
from gnomonkit_cmds import ramwatch as RW  # noqa: E402

NORMAL, LOW, IDLE = "normal", "low", "idle"
ALL8 = 0xFF                                # an eight-processor machine
T0 = 1_000_000.0                           # epoch seconds: start times in the fake list


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


class FakeMachine(S.Ops):
    """Processes with a parent, a start time, a priority and an affinity. A child started while its parent is
    low inherits low priority and the parent's affinity, as Windows does."""

    def __init__(self, cores=8):
        self.n, self.procs, self.prio, self.mask = cores, {}, {}, {}
        self.sess, self.fg, self.games, self.refuse, self.denied = {}, None, set(), set(), set()
        self.changes = []

    def spawn(self, pid, ppid, name, created, prio=None, mask=None):
        self.procs[pid] = {"pid": pid, "ppid": ppid, "name": name, "created": created}
        parent = self.prio.get(ppid)
        self.prio[pid] = prio or (parent if parent in (LOW, IDLE) else NORMAL)
        self.mask[pid] = mask if mask is not None else self.mask.get(ppid, (1 << self.n) - 1)

    def exit(self, pid):
        self.procs.pop(pid, None)

    # Ops
    def processes(self):
        return list(self.procs.values())

    def sessions(self):
        return dict(self.sess)

    def foreground(self):
        return self.fg

    def protected(self, plist, fg=None):
        from gnomonkit_cmds import jobqueue
        return set(jobqueue.protected_pids(plist, games=sorted(self.games), fg=self.fg or 0))

    NORMAL, LOWERED = NORMAL, LOW

    def priority(self, pid):
        return None if pid in self.denied else self.prio.get(pid)

    def set_low(self, pid, low):
        if pid in self.refuse or pid not in self.procs:
            return False
        self.prio[pid] = LOW if low else NORMAL
        self.changes.append(("prio", pid, low))
        return True

    def get_mask(self, pid):
        return (self.mask[pid], (1 << self.n) - 1) if pid in self.procs else None

    def set_mask(self, pid, mask):
        if pid in self.refuse or pid not in self.procs:
            return False
        self.mask[pid] = mask
        self.changes.append(("mask", pid, mask))
        return True

    def cores(self):
        return self.n


CFG = {"on": True, "cores_for_game": -1, "session_names": [], "never": ["audiodg", "dwm", "launcher-example"]}


def world():
    """A game (with a child), a session with a shell, a language server, an analysis server and a test runner,
    an unrelated editor, and a system process."""
    m = FakeMachine()
    m.spawn(10, 1, "game-example.exe", T0)
    m.spawn(11, 10, "game-helper.exe", T0 + 1)
    m.games = {"game-example"}
    m.spawn(100, 1, "agent-cli.exe", T0 + 10)
    m.sess = {100: T0 + 12}
    m.spawn(101, 100, "shell.exe", T0 + 20)
    m.spawn(102, 100, "langserver-example.exe", T0 + 21)
    m.spawn(103, 102, "analysis-example.exe", T0 + 22)
    m.spawn(104, 101, "testrunner-example.exe", T0 + 23)
    m.spawn(200, 1, "editor-example.exe", T0 + 5)
    m.spawn(300, 1, "audiodg.exe", T0)
    return m


GAME_CORES = 0b11                           # 8 processors: a quarter (2) left to the game, the lowest two
SESSION_MASK = ALL8 & ~GAME_CORES


def on(m, now=T0 + 100):
    return S.apply(True, ops=m, cfg=CFG, now=now)


def off(m, now=T0 + 900):
    return S.apply(False, ops=m, cfg=CFG, now=now)


def test_every_session_tree_process_goes_low_and_off_the_game_cores_and_the_game_is_untouched():
    m = world()
    res = on(m)
    tree = [100, 101, 102, 103, 104]
    assert sorted(res["lowered"]) == tree and sorted(res["narrowed"]) == tree
    assert all(m.prio[p] == LOW and m.mask[p] == SESSION_MASK for p in tree)
    for p in (10, 11, 200, 300):           # game, its child, an unrelated program, a system process
        assert m.prio[p] == NORMAL and m.mask[p] == ALL8
        assert not [c for c in m.changes if c[1] == p]
    assert res["held"] == 5 and res["game_cores"] == 2 and res["cores"] == 8


def test_a_process_started_during_play_is_covered_on_the_next_pass_and_everything_is_restored_after():
    m = world()
    on(m)
    m.spawn(105, 100, "codegen-example.exe", T0 + 150, prio=NORMAL, mask=ALL8)   # set its own priority at start
    m.spawn(106, 102, "worker-example.exe", T0 + 160)       # below a lowered server: inherits low + narrowed
    assert m.prio[105] == NORMAL and m.prio[106] == LOW
    res = on(m, now=T0 + 200)
    assert res["lowered"] == [105] and res["narrowed"] == [105]
    assert res["held"] == 7
    res = off(m)
    assert sorted(res["restored"]) == [100, 101, 102, 103, 104, 105, 106]
    for p in (100, 101, 102, 103, 104, 105, 106):
        assert m.prio[p] == NORMAL and m.mask[p] == ALL8, p
    assert m.prio[10] == NORMAL and m.mask[10] == ALL8
    assert S.summary() == ""
    assert json.loads(Path(S.record_path()).read_text())["held"] == {}


def test_a_process_already_below_normal_keeps_its_priority_and_is_not_raised_after():
    m = world()
    m.prio[104] = LOW                                        # runs low by its own choice, from before play
    on(m)
    assert ("prio", 104, True) not in m.changes
    off(m)
    assert m.prio[104] == LOW and m.mask[104] == ALL8


def test_a_held_process_that_raised_itself_is_lowered_again():
    m = world()
    on(m)
    m.prio[102] = NORMAL
    assert on(m, now=T0 + 200)["lowered"] == [102]


def test_a_refused_restore_stays_owed_and_is_retried():
    m = world()
    on(m)
    m.refuse = {103}
    res = off(m)
    assert 103 not in res["restored"] and res["owed"] == 1
    assert "still to put back" in S.summary()
    m.refuse = set()
    res = off(m, now=T0 + 1000)
    assert res["restored"] == [103] and m.prio[103] == NORMAL and m.mask[103] == ALL8


def test_a_reused_pid_is_never_restored_and_a_stale_session_record_is_not_a_root():
    m = world()
    on(m)
    m.exit(103)
    m.spawn(103, 1, "other-example.exe", T0 + 500)           # another program got the pid
    m.prio[103], m.mask[103] = LOW, 0b1                      # whatever it set itself
    off(m)
    assert m.prio[103] == LOW and m.mask[103] == 0b1
    m2 = FakeMachine()
    m2.spawn(500, 1, "reused-example.exe", T0 + 900)
    m2.sess = {500: T0 + 10}                                 # the session ended long ago; its pid was reused
    assert S.apply(True, ops=m2, cfg=CFG, now=T0 + 1000)["held"] == 0
    assert m2.prio[500] == NORMAL


def test_the_foreground_app_and_never_list_names_are_untouched_even_inside_a_session_tree():
    m = world()
    m.spawn(107, 100, "dwm.exe", T0 + 30)
    m.fg = 101
    on(m)
    assert m.prio[107] == NORMAL and m.prio[101] == NORMAL
    assert m.prio[102] == LOW


def test_a_name_from_the_setting_is_a_root_and_selection_needs_no_tool_names():
    m = world()
    m.sess = {}
    m.spawn(600, 1, "other-agent.exe", T0 + 40)
    m.spawn(601, 600, "anything-example.exe", T0 + 41)
    res = S.apply(True, ops=m, cfg=dict(CFG, session_names=["other-agent"]), now=T0 + 100)
    assert sorted(res["lowered"]) == [600, 601]


def test_cores_setting_zero_is_priority_only_and_off_changes_nothing():
    m = world()
    S.apply(True, ops=m, cfg=dict(CFG, cores_for_game=0), now=T0 + 100)
    assert m.prio[102] == LOW and m.mask[102] == ALL8
    off(m)
    m2 = world()
    assert S.apply(True, ops=m2, cfg=dict(CFG, on=False), now=T0 + 100)["held"] == 0
    assert not m2.changes


def test_a_failed_process_list_changes_nothing():
    m = world()
    on(m)
    m.changes.clear()
    res = S.apply(False, ops=m, cfg=CFG, procs=[], now=T0 + 900)
    assert res["error"] and not m.changes
    assert S.load()["held"]                                  # still owed for the next pass


@pytest.mark.parametrize("setting,n,want", [(-1, 8, 2), (-1, 16, 4), (-1, 12, 4), (-1, 4, 2), (-1, 2, 0),
                                            (0, 16, 0), (3, 16, 3), (8, 8, 6)])
def test_game_cores(setting, n, want):
    assert S.game_cores(setting, n) == want


def test_allowed_mask_skips_the_lowest_processors_the_system_has():
    assert S.allowed_mask(0xFF, 2) == 0xFC
    assert S.allowed_mask(0b1011_0000, 2) == 0b1000_0000
    assert S.allowed_mask(0b11, 2) == 0
    assert S.allowed_mask(0xFF, 0) == 0


def test_the_status_line_says_how_many_processes_and_cores_it_holds():
    m = world()
    on(m)
    line = S.summary()
    assert "5 agent-session processes at low priority" in line
    assert "2 of 8 cores left to the game, 5 processes kept off them" in line
    rec = {"time": T0, "reading": {}, "session_throttle": {"error": "the process list was empty"}}
    lines = RW.status_lines(rec, now=T0)
    assert any(x.startswith("session throttle: 5 agent-session") for x in lines)
    assert any("this pass changed nothing" in x for x in lines)


def test_the_live_machine_touches_nothing_with_the_probes_off(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_GAME_PROBE", "off")
    ops = S.Ops()
    assert ops.sessions() == {}
    assert ops.set_low(1, True) is False and ops.set_mask(1, 0b10) is False


# ---- review round: orphans, launchers and stream hosts, exact restore ---------------------------------------
def test_a_helper_whose_launcher_exited_stays_in_the_tree():
    m = world()
    off(m, now=T0 + 50)                                     # a pass before play learns the tree
    m.spawn(110, 100, "shim-example.exe", T0 + 60)
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 70)    # the shim is seen once
    m.spawn(111, 110, "langserver2-example.exe", T0 + 75)   # it starts a server ...
    m.exit(110)                                              # ... and exits: the server's parent is gone
    res = on(m)
    assert 111 in res["lowered"] and m.prio[111] == LOW and m.mask[111] == SESSION_MASK


def test_a_known_member_that_got_detached_is_still_covered():
    m = world()
    off(m, now=T0 + 50)
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 60)
    m.exit(101)                                              # the shell exits: the test runner below it is cut off
    res = on(m)
    assert 104 in res["lowered"]


def test_an_older_process_that_names_a_dead_member_pid_is_not_taken():
    m = world()
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 60)
    m.exit(101)
    m.spawn(120, 101, "unrelated-example.exe", T0 + 1)      # older than the member: a reused-pid coincidence
    on(m)
    assert m.prio[120] == NORMAL


def test_a_launcher_or_stream_host_started_by_a_session_is_untouched_with_everything_it_starts():
    m = world()
    m.spawn(130, 101, "launcher-example.exe", T0 + 30)      # started from the session's shell
    m.spawn(131, 130, "launcher-helper.exe", T0 + 31)       # its overlay or web helper, not on the games list
    m.spawn(132, 130, "game-example.exe", T0 + 32)
    on(m)
    for p in (130, 131, 132):
        assert m.prio[p] == NORMAL and m.mask[p] == ALL8, p
    assert m.prio[104] == LOW


def test_the_default_never_list_names_launchers_stream_hosts_and_input():
    never = S.settings()["never"]
    for name in ("steam", "sunshine", "obs64", "textinputhost", "audiodg"):
        assert name in never


def test_a_child_that_chose_a_lower_priority_during_play_keeps_it_after():
    m = world()
    on(m)
    m.spawn(140, 102, "indexer-example.exe", T0 + 150, prio=IDLE)   # sets itself to idle at start
    on(m, now=T0 + 200)
    off(m)
    assert m.prio[140] == IDLE


def test_a_process_that_changed_its_own_priority_during_play_is_not_forced_back_to_normal():
    m = world()
    on(m)
    m.prio[103] = IDLE                                       # it lowered itself further while held
    off(m)
    assert m.prio[103] == IDLE and m.mask[103] == ALL8


def test_turning_the_setting_off_during_play_puts_everything_back():
    m = world()
    on(m)
    S.apply(True, ops=m, cfg=dict(CFG, on=False), now=T0 + 200)
    assert all(m.prio[p] == NORMAL and m.mask[p] == ALL8 for p in (100, 101, 102, 103, 104))


def test_a_new_play_session_starts_its_own_clock():
    m = world()
    on(m)
    m.refuse = {103}
    off(m)                                                   # 103 is still owed
    m.refuse = set()
    m.spawn(150, 102, "between-example.exe", T0 + 1000, prio=LOW)   # started between two plays, low by itself
    on(m, now=T0 + 2000)
    off(m, now=T0 + 3000)
    assert m.prio[150] == LOW                                # never taken as inherited from the earlier play


def test_access_denied_processes_are_counted_in_the_status_line():
    m = world()
    m.denied = {102}
    res = on(m)
    assert res["refused"] == 1 and m.prio[102] == NORMAL
    assert "1 session process could not be changed" in S.summary()


# ---- round 2: sessions below a never-listed or foreground process, and the pass's own robustness ----------
SESSION_TREE = (100, 101, 102, 103, 104)


def below(parent_name, fg=False):
    """world(), with the session root started below a host process (pid 50) instead of the system's first one,
    and an unrelated program (51) the host started too."""
    m = world()
    m.spawn(50, 1, parent_name, T0 - 50)
    m.spawn(51, 50, "music-example.exe", T0 - 40)
    m.procs[100]["ppid"] = 50
    if fg:
        m.fg = 50
    return m


@pytest.mark.parametrize("host", ["desktop-shell-example.exe", "service-host-example.exe"])
def test_a_session_started_below_a_never_listed_host_is_still_throttled(host):
    m = below(host)
    cfg = dict(CFG, never=CFG["never"] + ["desktop-shell-example", "service-host-example"])
    res = S.apply(True, ops=m, cfg=cfg, now=T0 + 100)
    assert sorted(res["lowered"]) == list(SESSION_TREE)
    assert m.prio[50] == NORMAL and m.mask[50] == ALL8      # the host itself: untouched


def test_below_a_never_listed_host_a_launcher_inside_the_session_still_keeps_its_own_untouched():
    m = below("desktop-shell-example.exe")
    m.spawn(130, 101, "launcher-example.exe", T0 + 30)
    m.spawn(131, 130, "launcher-helper.exe", T0 + 31)
    cfg = dict(CFG, never=CFG["never"] + ["desktop-shell-example"])
    S.apply(True, ops=m, cfg=cfg, now=T0 + 100)
    assert m.prio[131] == NORMAL and m.mask[131] == ALL8 and m.prio[104] == LOW


def test_a_session_below_the_foreground_terminal_is_still_throttled():
    m = below("terminal-example.exe", fg=True)
    res = on(m)
    assert sorted(res["lowered"]) == list(SESSION_TREE)
    assert m.prio[50] == NORMAL and m.prio[51] == NORMAL


def test_the_foreground_app_inside_a_session_is_untouched_with_what_it_starts_and_the_rest_is_not():
    m = world()
    m.fg = 101                                               # an app the session started has the focus
    on(m)
    assert m.prio[101] == NORMAL and m.prio[104] == NORMAL  # it could be a game: its own processes stay
    assert m.prio[102] == LOW and m.prio[103] == LOW


def test_a_held_process_that_takes_the_focus_during_play_is_put_back_at_once():
    m = world()
    on(m)
    m.spawn(160, 100, "preview-example.exe", T0 + 150)       # an app the session opened ...
    on(m, now=T0 + 200)
    assert m.prio[160] == LOW
    m.fg = 160                                               # ... that the user brings to the front
    res = on(m, now=T0 + 300)
    assert 160 in res["restored"] and m.prio[160] == NORMAL and m.mask[160] == ALL8
    assert m.prio[102] == LOW


def test_what_a_session_left_behind_is_not_held_once_no_session_runs():
    m = world()
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 50)   # a pass learns the tree
    m.exit(100)                                             # the session ends; its server keeps running
    m.sess = {}
    res = on(m)
    assert res["lowered"] == [] and m.prio[102] == NORMAL


def test_a_helper_whose_launcher_no_pass_ever_saw_is_not_taken():
    """The limit of the orphan rule: a shim that starts a server and exits between two passes leaves nothing
    that ties the server to a session, and a program the user starts through a short-lived launcher looks the
    same, so neither is taken."""
    m = world()
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 50)
    m.spawn(170, 100, "shim-example.exe", T0 + 60)
    m.spawn(171, 170, "langserver3-example.exe", T0 + 61)
    m.exit(170)
    on(m)
    assert m.prio[171] == NORMAL


class Flaky(FakeMachine):
    def set_mask(self, pid, mask):
        if pid == 102:
            raise RuntimeError("synthetic failure")
        return super().set_mask(pid, mask)


def test_one_process_that_raises_loses_nothing_else_and_its_lowering_is_still_recorded():
    m = world()
    m.__class__ = Flaky
    res = on(m)
    assert m.prio[102] == LOW                                # lowered before its affinity call raised
    assert sorted(res["lowered"]) == list(SESSION_TREE) and res["failed"] == 1 and res["refused"] == 0
    assert "1 call failed (RuntimeError)" in S.summary()
    assert m.mask[103] == SESSION_MASK                       # the rest of the pass went on
    off(m)
    assert m.prio[102] == NORMAL                             # recorded, so put back


# ---- round 3 -------------------------------------------------------------------------------------------------
def test_a_game_a_session_started_keeps_its_helpers_untouched_once_it_has_the_focus():
    m = world()
    m.spawn(180, 101, "unlisted-game-example.exe", T0 + 30)  # not on the games list
    m.spawn(181, 180, "renderer-example.exe", T0 + 31)
    on(m)
    assert m.prio[181] == LOW                                # in the background it is session work
    m.fg = 180                                               # the user switches to it
    res = on(m, now=T0 + 200)
    assert 181 in res["restored"] and 180 in res["restored"]
    assert m.prio[181] == NORMAL and m.mask[181] == ALL8 and m.prio[180] == NORMAL
    m.spawn(182, 180, "anticheat-example.exe", T0 + 210)
    on(m, now=T0 + 300)
    assert m.prio[182] == NORMAL and m.prio[102] == LOW


def test_one_pass_that_finds_no_session_keeps_the_members_once():
    m = world()
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 50)
    m.spawn(190, 101, "shim-example.exe", T0 + 55)
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 60)
    m.spawn(191, 190, "server-example.exe", T0 + 65)
    m.exit(190)
    sess, m.sess = m.sess, {}                                # the session records could not be read once
    S.apply(False, ops=m, cfg=CFG, procs=m.processes(), now=T0 + 70)
    m.sess = sess
    on(m)
    assert m.prio[191] == LOW                                # its launcher is still known


def test_a_held_process_that_takes_its_original_cores_back_is_narrowed_again():
    m = world()
    on(m)
    m.mask[102] = ALL8
    res = on(m, now=T0 + 200)
    assert 102 in res["narrowed"] and m.mask[102] == SESSION_MASK
    off(m)
    assert m.mask[102] == ALL8


def test_the_throttle_settings_defaults_pass_their_own_checks():
    """-1 (the automatic core count) and the shipped never-touch list are values a user can write back."""
    from gnomonkit_cmds import _common as C
    cores, never = C.SCHEMA_BY_KEY["game.cores_for_game"], C.SCHEMA_BY_KEY["game.throttle_never"]
    assert C.check_value(cores, cores.default) is None and C.check_value(never, never.default) is None
    assert C.coerce(cores, "-1") == -1 and C.coerce(cores, "4") == 4
    with pytest.raises(ValueError):
        C.coerce(cores, "-2")
    budget = C.SCHEMA_BY_KEY["context.context_budget"]               # other whole numbers stay 0 or more
    with pytest.raises(ValueError):
        C.coerce(budget, "-1")
    assert C.check_value(budget, -1) is not None
    assert C.check_value(never, ["x"] * (never.max_items + 1)) is not None
