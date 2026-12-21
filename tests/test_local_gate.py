"""#787: no shipped local-model path reaches this machine's GPU while game mode is on.

Synthetic data only: a made-up game-mode state in a temp GNOMONKIT_HOME and a stubbed model server request.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core" / "hooks", ROOT / "plugins" / "interjector" / "hooks",
          ROOT / "plugins" / "interjector", ROOT / "plugins" / "core", ROOT / "plugins" / "supply-chain"):
    sys.path.insert(0, str(p))

import gk_localgate as LG  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    monkeypatch.delenv("GNOMONKIT_LOCAL_GATE", raising=False)
    monkeypatch.delenv("GNOMONKIT_GAME_LOCAL_MODELS", raising=False)
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    return tmp_path


def play(home, on=True, age=0.0, **kw):
    d = home / "ram"
    d.mkdir(parents=True, exist_ok=True)
    rec = {"time": time.time() - age, "on": on, "source": "load: examplegame (GPU 78% for 90 s)" if on else ""}
    rec.update(kw)
    (d / "game-state.json").write_text(json.dumps(rec), encoding="utf-8")


def test_nothing_is_held_without_play_or_a_state(home):
    assert LG.hold() is None and LG.allowed() == (True, "") and LG.gpu_options({"a": 1}) == {"a": 1}
    play(home, on=False)
    assert LG.hold() is None and LG.skipped() is None


def test_during_play_the_default_skips_with_a_plain_line(home):
    play(home)
    ok, line = LG.allowed(what="the local judge")
    assert not ok and "game mode is on (load: examplegame" in line and "the local judge stays off this machine's GPU" in line
    assert "skipped until play ends" in line and LG.skipped()
    assert LG.gpu_options({"temperature": 0}) == {"temperature": 0}        # nothing to add: the call is not made


def test_the_cpu_mode_runs_without_gpu_layers_and_an_external_command_is_still_skipped(home, monkeypatch):
    play(home)
    monkeypatch.setenv("GNOMONKIT_GAME_LOCAL_MODELS", "cpu")
    assert LG.allowed()[0] is True
    assert LG.gpu_options({"temperature": 0}) == {"temperature": 0, "num_gpu": 0}
    assert LG.skipped(what="the local digest agent") and "CPU only" in LG.skipped()
    monkeypatch.setenv("GNOMONKIT_GAME_LOCAL_MODELS", "nonsense")
    assert LG.mode() == "skip"                                             # an unknown value is the safe default


def test_the_profile_sets_the_mode(home, monkeypatch):
    play(home)
    (home / "none.toml").write_text('[game]\nlocal_models = "cpu"\n', encoding="utf-8")
    assert LG.mode() == "cpu"


@pytest.mark.parametrize("state", ["unreadable", "stale", "probe-error"])
def test_no_reading_means_the_call_goes_ahead(home, state):
    if state == "unreadable":
        (home / "ram").mkdir()
        (home / "ram" / "game-state.json").write_text("{not json", encoding="utf-8")
    elif state == "stale":
        play(home, age=LG.STATE_MAX_AGE_S + 60)
    else:
        play(home, error="OSError")
    assert LG.hold() is None and LG.allowed()[0] is True


# ---- each shipped path -------------------------------------------------------------------------------------
def test_the_local_digest_agent_is_not_run_during_play(home):
    from interjector import wakedigest as WD
    ran = []

    def run(argv, data, timeout):
        ran.append(argv)
        raise AssertionError("the agent must not run")

    play(home)
    assert WD.headline(["a report"], ["ask-local"], run=run) == ""
    out = WD.digest(["finding one", "finding two", "finding three"], ["ask-local"], run=run)
    assert ran == [] and out["ok"] is False and out["lines"] == ["finding one", "finding two", "finding three"]
    assert "local digest skipped: game mode is on" in out["note"]
    play(home, on=False)
    assert WD.game_hold() is None


def test_the_dispatch_judge_does_not_reach_the_model_server_during_play(home, monkeypatch):
    from interjector import startpass as SP
    import urllib.request
    calls = []
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(
        AssertionError("no request may be made")))
    play(home)
    with pytest.raises(RuntimeError, match="game mode is on"):
        SP.ask_local("a case", "example-model:3b")
    assert calls == []
    judge = SP.make_judge("local", "example-model:3b")
    assert judge({"prompt": "x"}) is None                                  # a refused call is no verdict


def test_the_orchestrator_model_and_the_cpu_mode_send_no_gpu_layers(home, monkeypatch):
    import ij_orchestrate as OR
    sent = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"message": {"content": "{}"}}).encode()

    monkeypatch.setattr(OR._OPENER, "open", lambda req, timeout=None: (sent.append(json.loads(req.data)), Resp())[1])
    play(home)
    with pytest.raises(RuntimeError, match="game mode is on"):
        OR.ask_ollama("p", "example-model:3b")
    assert sent == []
    monkeypatch.setenv("GNOMONKIT_GAME_LOCAL_MODELS", "cpu")
    OR.ask_ollama("p", "example-model:3b")
    assert sent[0]["options"] == {"temperature": 0, "num_gpu": 0}
    play(home, on=False)
    OR.ask_ollama("p", "example-model:3b")
    assert sent[1]["options"] == {"temperature": 0}                        # no play: the request is as before


def test_the_release_summary_is_held_during_play_and_runs_on_the_cpu_when_asked(home, monkeypatch):
    from supply_chain import llm
    monkeypatch.setenv("GNOMONKIT_OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("GNOMONKIT_OLLAMA_MODEL", "example-model:3b")
    bodies = []

    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"response": json.dumps({"summary": "ok", "signs": []})}).encode()

    def opener(req, timeout=None):
        bodies.append(json.loads(req.data))
        return R()

    summary = lambda: llm.Local(opener=opener).summarise("pkg 1.0 -> 1.1", "+print('x')")  # noqa: E731
    play(home)
    got = summary()
    assert got["status"].startswith("did not run: game mode is on") and bodies == []
    monkeypatch.setenv("GNOMONKIT_GAME_LOCAL_MODELS", "cpu")
    assert summary()["status"].startswith("ran") and bodies[0]["options"]["num_gpu"] == 0
    play(home, on=False)
    bodies.clear()
    assert summary()["status"].startswith("ran") and "num_gpu" not in bodies[0]["options"]


def test_the_status_line_says_what_is_held(home):
    from gnomonkit_cmds import ramwatch as RW
    rec = {"on": True, "source": "load: examplegame (GPU 78% for 90 s)", "since": time.time() - 600, "time": time.time()}
    line = RW.game_line(game_rec=rec, waiting=[])
    assert "local models" in line and "release check are skipped" in line
    assert "the GPU is not checked yet" in line                # nothing read from the model server yet (#855)
    assert "local models" not in RW.game_line(game_rec={"on": False}, waiting=[])


def test_the_two_copies_are_identical():
    a = (ROOT / "plugins" / "core" / "hooks" / "gk_localgate.py").read_bytes()
    b = (ROOT / "plugins" / "interjector" / "hooks" / "gk_localgate.py").read_bytes()
    assert a == b
