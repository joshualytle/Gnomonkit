"""`dispatch.sub_remote_control`: whether the subs dispatch starts get Remote Control (#991).

`follow` (the default) keeps today's behaviour: a sub gets Remote Control when Claude Code's
remoteControlAtStartup is on, and so leaves an entry in the Claude app's list that only a person can archive.
`off` starts subs without it. Primaries are not affected. Synthetic data only, on the fake `claude` and the env
fixture of test_session_roles.py.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_session_roles import env  # noqa: E402,F401  - the shared fixture


def _settings(on=True):
    cfg = Path(os.environ["CLAUDE_CONFIG_DIR"])
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "settings.json").write_text(json.dumps({"remoteControlAtStartup": on}), encoding="utf-8")


def _started(env):
    return [c for c in env["calls"]() if "--bg" in c]


def test_subs_follow_remote_control_by_default_and_start_without_it_when_off(env):
    _settings(True)
    rc, _, err = env["run"]("spawn", "demo-repo", "--task", "lint", "--no-work", "test")
    assert rc == 0, err
    assert "--remote-control" in _started(env)[-1]             # today's behaviour is the default
    rc, _, err = env["run"]("spawn", "demo-repo", "--task", "docs", "--no-work", "test",
                            GNOMONKIT_DISPATCH_SUB_REMOTE_CONTROL="off")
    assert rc == 0, err
    assert "--remote-control" not in _started(env)[-1]
    assert env["roles"]()  # recorded as usual


def test_a_primary_keeps_remote_control_with_subs_off(env):
    _settings(True)
    rc, _, err = env["run"]("spawn", "demo-repo", "--role", "primary", "--task", "release", "--no-work", "test",
                            GNOMONKIT_DISPATCH_SUB_REMOTE_CONTROL="off")
    assert rc == 0, err
    assert "--remote-control" in _started(env)[-1]


def test_an_unknown_value_is_ignored_and_the_default_kept(env):
    _settings(True)
    rc, _, err = env["run"]("spawn", "demo-repo", "--task", "lint", "--no-work", "test",
                            GNOMONKIT_DISPATCH_SUB_REMOTE_CONTROL="sometimes")
    assert rc == 0, err
    assert "--remote-control" in _started(env)[-1]
