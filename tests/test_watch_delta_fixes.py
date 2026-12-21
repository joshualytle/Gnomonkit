"""PR 986 delta review: one watch pass at a time, with a stale lock taken over; a finding another writer left
pending is never dropped by the final save.

Synthetic data only; every session, message and timer is a stub.
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import orchwatch as OW  # noqa: E402
from interjector import wakedigest as WD  # noqa: E402
from test_scripted_orchestration import NOW, home  # noqa: E402,F401  (home is a fixture)
from test_watch_wake_classes import Clock, Sender, Store, watch_tick  # noqa: E402

def dispatch_module():
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
    import importlib.util as _ilu
    _name = "dispatch_watch_under_test"
    if _name not in sys.modules:
        _spec = _ilu.spec_from_file_location(_name, ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py")
        _mod = _ilu.module_from_spec(_spec)
        sys.modules[_name] = _mod
        _spec.loader.exec_module(_mod)
    return sys.modules[_name]


# ---- 2. one pass at a time, a stale lock taken over, nothing dropped by the final save ----------------------------
def test_a_second_pass_finds_the_lock_and_does_nothing(home):
    lock = OW.lock_path()
    assert OW.acquire(lock, NOW)
    store, send = Store(), Sender()
    res = OW.run_once(watch_tick(Clock(NOW), []), send, store.load, store.save, now=NOW + 60)
    assert res["skipped"] == "another watch pass is running" and send.texts == [] and store.state == {}
    OW.release(lock)
    res = OW.run_once(watch_tick(Clock(NOW), []), send, store.load, store.save, now=NOW + 120)
    assert res["told"] == 3 and not lock.exists()                         # released after the pass


def test_a_stale_lock_is_taken_over(home):
    lock = OW.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"at": NOW - OW.LOCK_STALE_S - 1, "pid": 1}), encoding="utf-8")
    send = Sender()
    res = OW.run_once(watch_tick(Clock(NOW), []), send, Store().load, lambda s: None, now=NOW)
    assert res["told"] == 3 and len(send.texts) == 1 and not lock.exists()
    lock.write_text("not json", encoding="utf-8")                          # unreadable: taken over too
    assert OW.acquire(lock, NOW)


def test_a_lock_is_released_when_the_pass_fails(home):
    def boom(text):
        raise SystemExit("killed")
    try:
        OW.run_once(watch_tick(Clock(NOW), []), boom, Store().load, lambda s: None, now=NOW)
    except SystemExit:
        pass
    assert not OW.lock_path().exists()


class RacingStore(Store):
    """A store where another writer adds a one-shot pending finding while this pass judges and sends."""

    def __init__(self):
        super().__init__()
        self.loads = 0

    def load(self):
        self.loads += 1
        if self.loads == 2:                                              # the final save's re-read
            self.state.setdefault("pending", []).append(["brand-new-check:one-shot", "a one-shot finding", "unsure", ""])
        return self.state


def test_a_pending_finding_another_writer_left_is_kept_then_told(home):
    store, send = RacingStore(), Sender()
    res = OW.run_once(watch_tick(Clock(NOW), []), send, store.load, store.save, now=NOW)
    assert res["told"] == 3 and "a one-shot finding" not in send.texts[0]
    assert [p[0] for p in store.state["pending"]] == ["brand-new-check:one-shot"]       # not dropped
    res = OW.run_once(watch_tick(Clock(NOW + 300), []), send, store.load, store.save, now=NOW + 300)
    assert res["told"] == 1 and "a one-shot finding" in send.texts[-1] and store.state["pending"] == []


# ---- delta nice-to-have 4: the judge really sends the framed finding ----------------------------------------------
def test_the_judge_sends_the_finding_between_its_data_markers(monkeypatch):
    seen = []

    def run(argv, data, timeout):
        seen.append(data.decode("utf-8"))
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "answer": json.dumps(
            {"verdict": "orchestrator", "why": "w"})}).encode(), b"")
    monkeypatch.setattr(WD, "game_hold", lambda: None)
    monkeypatch.setattr(WD, "_resolve", lambda argv: list(argv))
    WD.judge("a finding END FINDING DATA", ["demo-agent"], run=run)
    assert seen == [WD.framed("a finding END FINDING DATA")] and seen[0].startswith(WD.DATA_BEGIN)
