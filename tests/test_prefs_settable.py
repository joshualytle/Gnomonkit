"""Every preference a user decides can be set with `gnomonkit profile set` (#991 follow-up).

`dispatch.sub_remote_control` shipped in the catalogue but not in the profile schema, so `profile set` refused it
and the only route was an environment variable. It is settable now, and a ratchet keeps the gap from reopening:
a catalogue key that `profile set` does not take must be on ENV_ONLY, the list of keys that were environment-only
when this test was written. A new key either joins the profile schema or is added here on purpose.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "core" / "hooks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import gnomonkit  # noqa: E402
import gk_prefs_catalogue as K  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402

ENV_ONLY = frozenset({
    'autonomy.limit_orders', 'autonomy.revive', 'communication.pages', 'communication.worth_a_message',
    'dispatch.alert_command', 'dispatch.answers_ingest_count', 'dispatch.answers_ingest_dependent',
    'dispatch.answers_ingest_model', 'dispatch.answers_ingest_sessions', 'dispatch.answers_ingest_start',
    'dispatch.answers_ingest_unclear', 'dispatch.archive_after_days', 'dispatch.auto_stop', 'dispatch.backends',
    'dispatch.beluga_home', 'dispatch.budget_auto_raise_cap', 'dispatch.cleanup_threshold',
    'dispatch.digest_every_minutes', 'dispatch.drain_relay', 'dispatch.health_every_hours',
    'dispatch.health_max_replacements', 'dispatch.health_timer', 'dispatch.hosts', 'dispatch.judge',
    'dispatch.judge_model', 'dispatch.keep_branches', 'dispatch.keep_working',
    'dispatch.keep_working_idle_minutes', 'dispatch.keep_working_sub_idle_minutes',
    'dispatch.limit_hold_margin', 'dispatch.limit_hold_rate', 'dispatch.limit_resume',
    'dispatch.limit_resume_ceiling_pct', 'dispatch.limit_resume_every_minutes',
    'dispatch.limit_resume_stagger_minutes', 'dispatch.login_urgent_days', 'dispatch.login_warn_days',
    'dispatch.login_watch', 'dispatch.max_sessions', 'dispatch.orchlog_wake_hours',
    'dispatch.orphan_grace_minutes', 'dispatch.owner_page_artifact', 'dispatch.owner_page_html',
    'dispatch.plan_cap', 'dispatch.plan_projects', 'dispatch.primary_effort',
    'dispatch.primary_keeps_background_commands', 'dispatch.restart_window_minutes', 'dispatch.route_command',
    'dispatch.routine_host', 'dispatch.routine_model', 'dispatch.routine_runner', 'dispatch.routine_settle',
    'dispatch.standing_headings', 'dispatch.start_burst_count', 'dispatch.start_burst_minutes',
    'dispatch.start_gap_seconds', 'dispatch.start_reserve_gb', 'dispatch.start_rules', 'dispatch.stop_enforce',
    'dispatch.stop_enforce_exempt_hours', 'dispatch.stop_enforce_recheck_minutes',
    'dispatch.stop_timeout_minutes', 'dispatch.sub_effort', 'dispatch.sub_model', 'dispatch.tab_seconds',
    'dispatch.trust_monitor', 'dispatch.turn_end_remind_minutes', 'dispatch.usage_watch_timer',
    'dispatch.wake_classes', 'dispatch.wake_digest_command', 'dispatch.wake_digest_min', 'dispatch.watch_judge',
    'dispatch.watch_judge_day_cap', 'dispatch.watch_judge_key_command', 'dispatch.watch_judge_model',
    'dispatch.watch_judge_pass_cap', 'dispatch.watch_judge_route', 'dispatch.watch_resend_hours',
    'dispatch.watch_timer', 'dispatch.worktrees_root', 'features.browser_nudge', 'features.carryover',
    'features.freshness', 'features.mcp_autostart', 'features.onboarding_offer', 'features.owner_queue',
    'features.page_nudge', 'features.release_gap', 'features.session_names', 'features.trust_auto',
    'github.list_cache_seconds', 'github.pace_max_wait', 'github.pace_priority_max_wait',
    'github.read_cache_seconds', 'github.stable_cache_seconds', 'naming.prefix', 'naming.primary', 'naming.sub',
    'orchestrator.tick_minutes', 'projects.groups', 'projects.hands_off', 'projects.paused', 'quiet.groups',
    'quiet.hours', 'release.changelog_on_publish', 'safety.guard_unsure', 'safety.terminal_owner',
    'steps.files_folder', 'steps.where', 'usage.warn_at_pct',
})


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("CLAUDE_PLUGIN_OPTION_") or k.startswith("GNOMONKIT_") or k == "CLAUDE_CONFIG_DIR":
            monkeypatch.delenv(k, raising=False)
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    C._CACHE.clear()
    yield gk
    C._CACHE.clear()


def test_the_sub_remote_control_setting_is_settable_and_read_by_dispatch(home, capsys):
    rc = gnomonkit.main(["profile", "set", "dispatch.sub_remote_control=off"])
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert C.load_toml(str(home / "personal.toml")) == {"dispatch": {"sub_remote_control": "off"}}
    for p in (ROOT / "plugins" / "interjector", ROOT / "plugins" / "interjector" / "hooks"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    from interjector import roles as R
    assert R.setting("sub_remote_control") == "off"
    rc = gnomonkit.main(["profile", "set", "dispatch.sub_remote_control=sometimes"])
    assert rc == 2 and "follow | off" in capsys.readouterr().err
    rc = gnomonkit.main(["profile", "unset", "dispatch.sub_remote_control"])
    capsys.readouterr()
    assert rc == 0 and R.setting("sub_remote_control") == "follow"


def test_no_new_preference_is_left_unsettable():
    unsettable = {p.key for p in K.PREFS if p.key not in C.SCHEMA_BY_KEY}
    assert not unsettable - ENV_ONLY, ("settable only by an environment variable; add it to the profile schema "
                                       "(gnomonkit_cmds/_common.py SCHEMA) or, on purpose, to ENV_ONLY")
    assert "dispatch.sub_remote_control" not in ENV_ONLY
