"""Onboarding: the scripted fresh-user walkthrough, the coverage of every setting, and resuming an
interrupted setup. Synthetic data only, in scratch folders under tmp_path."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _onboarding_coverage as OC  # noqa: E402

HOOK = os.path.join(CORE, "hooks", "session_profile.py")
GK = os.path.join(CORE, "gnomonkit.py")


def test_fresh_user_walkthrough_passes(tmp_path):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "onboarding_walkthrough.py"), str(tmp_path)],
                       capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "walkthrough passed" in r.stdout


def test_every_setting_is_covered():
    rows = OC.rows()
    keys = [k for k, _d, _c, _w in rows]
    assert len(keys) == len(set(keys)), "a setting is listed twice"
    sys.path.insert(0, os.path.join(CORE, "hooks"))
    import gk_prefs_catalogue as cat
    for p in cat.PREFS:
        assert p.key in keys
    for s in C.SCHEMA:
        assert s.key in keys
    for key, _d, cls, where in rows:
        assert cls in OC.CLASSES and where, key


def test_default_set_is_asked_and_blocks_are_for_the_terminal():
    by_key = {k: (c, w) for k, _d, c, w in OC.rows()}
    for s in C.SCHEMA:
        if s.group == "default":
            assert by_key[s.key][0] == "asked", s.key
    assert all(c == "terminal" for k, (c, _w) in by_key.items() if k.startswith("blocks."))
    assert by_key["notices.whats_new"][0] == "advanced"
    if "queue.hidden_desktop" in by_key:   # once the hidden desktop is in: a default, asked after the update
        assert by_key["queue.hidden_desktop"][0] == "advanced"


def test_coverage_rows_do_not_depend_on_the_os_they_run_on(monkeypatch):
    from gnomonkit_cmds import _whatsnew as W
    by_os = {}
    for name in ("windows", "macos", "linux"):
        monkeypatch.setattr(W, "this_os", lambda name=name: name)
        by_os[name] = OC.rows()
    assert by_os["linux"] == by_os["windows"] == by_os["macos"]
    # A note for one OS still shows up, with its OS named, when the table is built on another.
    os_only = {a["key"]: a["os"] for e in W.load_notes(os_name="all") for a in e.get("ask") or [] if a["os"]}
    for key, names in os_only.items():
        if all(n == "linux" for n in names):
            continue
        where = {k: w for k, _d, _c, w in by_os["linux"]}.get(key, "")
        assert "asked after the update" in where and "(" + ", ".join(names) + ")" in where, (key, where)


def test_coverage_table_in_the_docs_is_current():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "onboarding_coverage.py"), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def env_for(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_", "CLAUDE_CODE_"))}
    env.update(GNOMONKIT_HOME=str(tmp_path / "gk"), GNOMONKIT_PERSONAL_PROFILE=str(tmp_path / "personal.toml"))
    env.update(extra)
    return env


def start(tmp_path, source="startup", **extra):
    r = subprocess.run([sys.executable, HOOK], input=json.dumps({"hook_event_name": "SessionStart", "source": source,
                                                                 "cwd": str(tmp_path)}),
                       capture_output=True, text=True, env=env_for(tmp_path, **extra), timeout=60)
    assert r.returncode == 0
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""


def gk(tmp_path, *args):
    return subprocess.run([sys.executable, GK, *args], capture_output=True, text=True, env=env_for(tmp_path),
                          timeout=60)


def test_resume_is_offered_twice_then_one_line(tmp_path):
    (tmp_path / "personal.toml").write_text('[communication]\ndecisions = "prose"\n', encoding="utf-8")
    assert gk(tmp_path, "setup", "progress", "defaults").returncode == 0
    assert start(tmp_path, source="resume").count("SETUP NOT FINISHED") == 0     # only a fresh start offers
    assert "Offer 1 of 2" in start(tmp_path)
    assert "Offer 2 of 2" in start(tmp_path)
    ctx = start(tmp_path)
    assert "SETUP NOT FINISHED" not in ctx and "was not finished" in ctx
    assert "SETUP NOT FINISHED" not in start(tmp_path, GNOMONKIT_NO_ONBOARDING="1")


def test_progress_refuses_an_unknown_step_and_stops_after_done(tmp_path):
    r = gk(tmp_path, "setup", "progress", "nonsense")
    assert r.returncode == 2 and "disclaimer" in r.stderr
    assert gk(tmp_path, "setup", "done").returncode == 0
    r = gk(tmp_path, "setup", "progress", "memory")
    assert r.returncode == 0 and "already done" in r.stdout
    assert json.loads((tmp_path / "gk" / "onboarding.json").read_text())["state"] == "done"
    assert gk(tmp_path, "setup", "status", "extra").returncode == 2
