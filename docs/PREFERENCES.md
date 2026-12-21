# Preferences

Every behaviour a person can change is one entry in the preference catalogue
(`plugins/core/hooks/gk_prefs_catalogue.py`): its key, kind, default, group, scope, tier, the one-line question
that asks it, the components that enforce it, and, for a key only the user may loosen, which direction is
stricter.

This is build part 1 of eight. It ships the catalogue and a **read-only** reader. Nothing is written or moved
yet: `gnomonkit profile set`, the plugin options and the existing state files stay the way to change things.

## What exists

- `gk_prefs_catalogue.py`: the entries, plus the structured stores that keep their own file (grants, folder
  trust, token access, usage allocation, limit orders, week picks, CI runners, agent jobs cap). Standard
  library only. Core and the interjector carry byte-identical copies; a test keeps them identical.
- `gk_prefs.py`: `get`, `explain` and `check` through a `Reader`.
- `gnomonkit pref show | check | migrate | coverage`.

## Precedence

This part only reads, and nothing has moved onto the reader yet, so `get()` reports **the value the component
that uses the key reads today**, source by source, in that component's own order. Most keys: an override (a
plugin option `CLAUDE_PLUGIN_OPTION_X`, then `GNOMONKIT_X`, then any environment name the entry lists) wins over
the profile, which wins over the default. A few keys read in their own way and the reader mirrors each: the
session cap (a person and an agent read different sources), the limit-orders switch (a file; any readable file
counts as set), the host, backend, alert-command and second-backend-folder settings (the environment wins over
the profile), the guard levels, the memory features, auto handoff and the naming templates. `projects.root` is
read by the grants guard from `GNOMONKIT_PROJECTS_ROOT` first, and by cleanup and reconcile from the plugin
option first; the reader reports the option-first order, and the divergence is listed as a finding for a later part.

What a later part will change is reported **separately**: for a key only the user may change, an override that
is looser than the stored value is in use today, so it is the value, and it is also listed as `looser` (in
`pref show KEY` and `pref check`: "looser override in use; will be ignored once the readers move"). Nothing is
ignored in this part.

Values that can carry a credential (commands, addresses, hosts, tokens, passwords, URLs) and anything that
matches the repository's secret patterns are shown as `(set, hidden)` or masked, in `pref show`, `migrate`,
`explain` and the bad-override message. A bad override value is never echoed, not even in part.

## What a value says about itself

Each value carries its source: `default`, `imported` (read from an existing profile or state file),
`override:<NAME>`. `decided` is true for anything that is not the default, so an untouched profile reports every
key undecided. `explain` says which in one sentence, for example: "You have not decided this; the default is
normal. Change it on the board (Preferences, Basics) or tell me."

## A file that cannot be read

A profile that is missing gives defaults. One that is broken, a folder, or not text gives defaults too, plus a
problem in `pref check`; the reader never raises. Where the component reads a state file, the reader reports what
the component does: an unreadable limit-orders file is off. For the few keys that no component reads yet and
where looser is risky (`safety.guard_unsure`, `safety.terminal_owner`, `release.changelog_on_publish`), the
reader reports the strictest value while the profile cannot be read; no component's behaviour changes by it.

## Migration dry run

`gnomonkit pref migrate` lists what a first import would take from today's files and changes nothing: the values
it would import, the settings that fold into a new key (`dispatch.paused_projects` into `projects.paused`,
`dispatch.revive` into `autonomy.revive`, `dispatch.turn_end_nudge = false` into `blocks.turn_end_nudge = "off"`),
the settings it leaves out and why, user-tier values looser than the default, and keys it does not know.

## Python versions

On Python 3.11 and later the reader uses `tomllib`. Below that it falls back to the same small reader the other
hooks use. A test checks the fallback agrees with `tomllib` on a sample profile.

## Coverage

`gnomonkit pref coverage --markdown` prints the table of entries and the components that enforce them. A key
whose enforcement arrives in a later build part is marked `later=N` in the catalogue and shown as "arrives in
part N"; the catalogue's own test refuses an entry that names neither.

## Onboarding coverage

Every setting, and where onboarding covers it: **asked** (a question in the onboarding skill, its default
offered), **terminal** (asked by the security part of setup in your own terminal: permissions an agent may not
set), **advanced** (works at its default, explained in `gnomonkit profile show`; asked only when you say
"advanced"), **environment** (works at its default; an environment variable or the board changes it),
**recorded** (written by setup itself) or **later** (in the catalogue, read by nothing yet). A setting a release
adds that needs your choice is also asked once, after the update that adds it. `gnomonkit setup coverage` prints
the same table for the installed version.

<!-- onboarding-coverage:start -->
20 asked, 12 terminal, 128 advanced, 102 environment, 1 recorded, 13 later.

| Setting | Default | Covered as | Where |
|---|---|---|---|
| `communication.decisions` | numbered | asked | onboarding step 2 (the default set) |
| `communication.reply_length` | normal | asked | onboarding step 2 (the default set) |
| `working.ask_before_acting` | risky | asked | onboarding step 2 (the default set) |
| `communication.explanation_level` | standard | advanced | onboarding step 4 on request; `profile set` |
| `communication.pages` | normal | later | not read yet (arrives in build part 6) |
| `communication.worth_a_message` | decisions-and-done | later | not read yet (arrives in build part 6) |
| `delivery.merge` | agent | asked | onboarding step 2 (the default set) |
| `delivery.merge_ask_for` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `safety.always_confirm` | deleting data, force-pushes and histo... | asked | onboarding step 2 (the default set) |
| `autonomy.revive` | True | environment | `GNOMONKIT_DISPATCH_REVIVE` |
| `autonomy.limit_orders` | True | environment | the board (Preferences) |
| `working.remote` | no | asked | onboarding step 2 (the default set), saved by `setup remote on|off` |
| `steps.where` | either | later | not read yet (arrives in build part 6) |
| `steps.files_folder` | ~/.gnomonkit/outbox | later | not read yet (arrives in build part 6) |
| `context.context_budget` | 250000 | asked | onboarding step 2 (the default set) |
| `context.auto_handoff` | True | advanced | onboarding step 4 on request; `profile set` |
| `context.hard_line` | 0 | advanced | onboarding step 4 on request; `profile set` |
| `context.orchestrator_start` | lean | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.primary_client` | any | asked | onboarding step 2 (the default set) (the agent-view question; `setup remote on` sets it too) |
| `dispatch.cleanup` | safe | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.primary_model` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.sub_model` | sonnet | environment | `GNOMONKIT_DISPATCH_SUB_MODEL` |
| `dispatch.primary_effort` | medium | environment | `GNOMONKIT_DISPATCH_PRIMARY_EFFORT` |
| `dispatch.sub_effort` | medium | environment | `GNOMONKIT_DISPATCH_SUB_EFFORT` |
| `dispatch.max_sessions` | 8 | environment | `GNOMONKIT_DISPATCH_MAX` |
| `orchestrator.tick_minutes` | 60 | later | not read yet (arrives in build part 6) |
| `memory.lessons` | auto | asked | onboarding step 2 (the default set) |
| `ram.commit_hold_pct` | 92 | advanced | onboarding step 4 on request; `profile set` |
| `queue.stopped_running` | finish | advanced | onboarding step 4 on request; `profile set` |
| `queue.hidden_desktop` | all | advanced | onboarding step 4 on request; `profile set`; asked after the update that adds it (windows) |
| `queue.plan_ceiling_pct` | 90 | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.limit_resume` | True | environment | `GNOMONKIT_DISPATCH_LIMIT_RESUME` |
| `usage.warn_at_pct` | 80 | later | not read yet (arrives in build part 6) |
| `projects.root` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `projects.paused` | (none) | environment | `GNOMONKIT_DISPATCH_PAUSED_PROJECTS` |
| `projects.hands_off` | (none) | later | not read yet (arrives in build part 6) |
| `projects.groups` | (none) | later | not read yet (arrives in build part 6) |
| `quiet.hours` | (none) | later | not read yet (arrives in build part 6) |
| `quiet.groups` | (none) | later | not read yet (arrives in build part 6) |
| `blocks.interlock` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.heredoc` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.game_mode` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.history_check` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.reply_check` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.turn_end_nudge` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.worktree_guard` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `blocks.retired_forward` | keep | terminal | `setup security` (its `blocks setup` part), or the board's switches |
| `safety.guard_unsure` | block | later | not read yet (arrives in build part 8) |
| `safety.terminal_owner` | changes | later | not read yet (arrives in build part 8) |
| `delivery.commit_email` | noreply | asked | onboarding step 2 (the default set) |
| `delivery.prs` | always | asked | onboarding step 2 (the default set) |
| `release.changelog_on_publish` | True | later | not read yet (arrives in build part 6) |
| `context.orchestrator_budget` | 150000 | asked | onboarding step 2 (the default set) |
| `context.max_compactions` | 2 | asked | onboarding step 2 (the default set) |
| `context.manual_compactions` | 1 | asked | onboarding step 2 (the default set) |
| `machine.shell` | (none) | asked | session start: the machine questions |
| `machine.kind` | (none) | asked | session start: the machine questions |
| `delivery.test_style` | match-repo | asked | onboarding step 2 (the default set) |
| `orchestrator.mode` | off | asked | onboarding step 2 (the default set) |
| `working.subagents` | normal | advanced | onboarding step 4 on request; `profile set` |
| `orchestrator.model` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `plan.label` | (none) | asked | onboarding step 2 (the default set) (the plan question, saved by `plan set`; skipped: unknown); asked after the update that adds it |
| `plan.monthly_usd` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `plan.bill_day` | (none) | asked | onboarding step 2 (the default set) (the plan question, saved by `plan set`; skipped: unknown); asked after the update that adds it |
| `plan.api_credit_usd` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.ci` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.ci_runner_label` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.hosted_minutes_budget` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.hosted_ci_account` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.hosted_ci_shares` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.hosted_ci_warn_pct` | 80 | advanced | onboarding step 4 on request; `profile set` |
| `code.style` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `paths.scratch_root` | ~/.gnomonkit/scratch | advanced | onboarding step 4 on request; `profile set` |
| `alerts.destination` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `alerts.issues_only` | False | advanced | onboarding step 4 on request; `profile set` |
| `corrections.repo` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `memory.history` | auto | advanced | onboarding step 4 on request; `profile set` |
| `memory.backends` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `memory.exclude_projects` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `memory.history_keep_days` | 365 | advanced | onboarding step 4 on request; `profile set` |
| `memory.history_max_mb` | 1024 | advanced | onboarding step 4 on request; `profile set` |
| `work.repo` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `work.allow_public` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `ado.work_item_type` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `ado.closed_state` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `projects.reference_repo` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `projects.repos` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `ram.commit_floor_gb` | 4 | advanced | onboarding step 4 on request; `profile set` |
| `ram.watch_minutes` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `ram.trim_used_pct` | 85 | advanced | onboarding step 4 on request; `profile set` |
| `ram.trim_steps` | working_sets, modified, standby | advanced | onboarding step 4 on request; `profile set` |
| `ram.trim_cooldown_minutes` | 15 | advanced | onboarding step 4 on request; `profile set` |
| `ram.alert_cooldown_minutes` | 60 | advanced | onboarding step 4 on request; `profile set` |
| `ram.reap` | dry-run | advanced | onboarding step 4 on request; `profile set` |
| `ram.reap_names` | flutter_tester, dart, dartaotruntime,... | advanced | onboarding step 4 on request; `profile set` |
| `ram.reap_min_age_minutes` | 30 | advanced | onboarding step 4 on request; `profile set` |
| `ram.worktree_roots` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `ram.game_processes` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `game.detect_fullscreen` | True | advanced | onboarding step 4 on request; `profile set` |
| `game.detect_libraries` | True | advanced | onboarding step 4 on request; `profile set` |
| `game.detect_load` | True | advanced | onboarding step 4 on request; `profile set` |
| `game.load_gpu_pct` | 40 | advanced | onboarding step 4 on request; `profile set` |
| `game.load_cpu_pct` | 25 | advanced | onboarding step 4 on request; `profile set` |
| `game.load_window_seconds` | 60 | advanced | onboarding step 4 on request; `profile set` |
| `game.load_ignore` | chrome, msedge, firefox, brave, opera... | advanced | onboarding step 4 on request; `profile set` |
| `game.window_alone_counts` | False | advanced | onboarding step 4 on request; `profile set` |
| `game.library_roots` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `game.unload_models` | True | advanced | onboarding step 4 on request; `profile set` |
| `game.model_server` | http://127.0.0.1:11434 | advanced | onboarding step 4 on request; `profile set` |
| `game.fullscreen_ignore` | explorer, lockapp, searchhost, shelle... | advanced | onboarding step 4 on request; `profile set` |
| `game.launchers` | steam | advanced | onboarding step 4 on request; `profile set` |
| `game.linger_minutes` | 10 | advanced | onboarding step 4 on request; `profile set` |
| `game.local_models` | skip | advanced | onboarding step 4 on request; `profile set` |
| `game.window_jobs` | wait | advanced | onboarding step 4 on request; `profile set` |
| `game.memory_share_pct` | 30 | advanced | onboarding step 4 on request; `profile set` |
| `game.heavy_slots` | 1 | advanced | onboarding step 4 on request; `profile set` |
| `game.session_throttle` | True | advanced | onboarding step 4 on request; `profile set` |
| `game.cores_for_game` | -1 | advanced | onboarding step 4 on request; `profile set` |
| `game.session_names` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `game.throttle_never` | system, smss, csrss, wininit, winlogo... | advanced | onboarding step 4 on request; `profile set` |
| `ram.vm_cpu` | True | advanced | onboarding step 4 on request; `profile set` |
| `game.vm_cpu_pct` | 25 | advanced | onboarding step 4 on request; `profile set` |
| `game.vm_throttle_command` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `game.vm_undo_command` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `game.window_kinds` | drive, emulator | advanced | onboarding step 4 on request; `profile set` |
| `game.gpu_commands` | ollama run, ollama serve, llama-serve... | advanced | onboarding step 4 on request; `profile set` |
| `game.window_commands` | flutter run, flutter drive, flutter e... | advanced | onboarding step 4 on request; `profile set` |
| `game.report_hours` | 4 | advanced | onboarding step 4 on request; `profile set` |
| `ram.log_keep` | 2000 | advanced | onboarding step 4 on request; `profile set` |
| `ram.explain_margin_points` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `ram.explain_large_gb` | 4 | advanced | onboarding step 4 on request; `profile set` |
| `ram.trim_overdue_hours` | 24 | advanced | onboarding step 4 on request; `profile set` |
| `ram.history_minutes` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `ram.history_keep_hours` | 168 | advanced | onboarding step 4 on request; `profile set` |
| `ram.growth_alert_gb_per_hour` | 1 | advanced | onboarding step 4 on request; `profile set` |
| `ram.growth_alert_share_pct` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `ram.burst_jump_points` | 8 | advanced | onboarding step 4 on request; `profile set` |
| `ram.burst_cooldown_minutes` | 10 | advanced | onboarding step 4 on request; `profile set` |
| `ram.burst_groups` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `ram.burst_procs` | 3 | advanced | onboarding step 4 on request; `profile set` |
| `queue.floor_gb` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `queue.heavy_slots` | 2 | advanced | onboarding step 4 on request; `profile set` |
| `queue.estimates` | test=4, build=6, emulator=6, drive=4,... | advanced | onboarding step 4 on request; `profile set` |
| `queue.default_gb` | 2 | advanced | onboarding step 4 on request; `profile set` |
| `queue.poll_seconds` | 15 | advanced | onboarding step 4 on request; `profile set` |
| `queue.settle_seconds` | 120 | advanced | onboarding step 4 on request; `profile set` |
| `queue.alone_after_minutes` | 10 | advanced | onboarding step 4 on request; `profile set` |
| `queue.max_wait_minutes` | 30 | advanced | onboarding step 4 on request; `profile set` |
| `queue.lease_minutes` | 120 | advanced | onboarding step 4 on request; `profile set` |
| `queue.log_keep` | 2000 | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.projects` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.paused_mode` | last | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.max_questions` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.followups` | 1 | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.voice` | buttery | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.speak` | True | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.since_days` | 14 | advanced | onboarding step 4 on request; `profile set` |
| `plan_session.speakers` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `journal.planning_every_hours` | 24 | advanced | onboarding step 4 on request; `profile set` |
| `orch.check_hours` | 24 | advanced | onboarding step 4 on request; `profile set` |
| `journal.silent_hours` | 3 | advanced | onboarding step 4 on request; `profile set` |
| `browser.plugins` | playwright@claude-plugins-official | advanced | onboarding step 4 on request; `profile set` |
| `notices.whats_new` | all | advanced | onboarding step 4 on request; `profile set` |
| `notices.tool_notes_max` | 12 | advanced | onboarding step 4 on request; `profile set` |
| `work.stale_hours` | 24 | advanced | onboarding step 4 on request; `profile set` |
| `work.approval_watch` | on | advanced | onboarding step 4 on request; `profile set` |
| `work.approval_phrases` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `work.deferral_phrases` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `agent_jobs.folder` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.auto_stop` | True | environment | `GNOMONKIT_DISPATCH_AUTO_STOP` |
| `dispatch.stop_timeout_minutes` | 15 | environment | `GNOMONKIT_DISPATCH_STOP_TIMEOUT_MINUTES` |
| `dispatch.tab_seconds` | 20 | environment | `GNOMONKIT_DISPATCH_TAB_SECONDS` |
| `dispatch.cleanup_threshold` | 3 | environment | `GNOMONKIT_DISPATCH_CLEANUP_THRESHOLD` |
| `dispatch.orphan_grace_minutes` | 60 | environment | `GNOMONKIT_DISPATCH_ORPHAN_GRACE_MINUTES` |
| `dispatch.restart_window_minutes` | 10 | environment | `GNOMONKIT_DISPATCH_RESTART_WINDOW_MINUTES` |
| `dispatch.worktrees_root` | (none) | environment | `GNOMONKIT_DISPATCH_WORKTREES_ROOT` |
| `dispatch.archive_after_days` | 0 | environment | `GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS` |
| `dispatch.plan_cap` | 3 | environment | `GNOMONKIT_DISPATCH_PLAN_CAP` |
| `dispatch.plan_projects` | (none) | environment | `GNOMONKIT_DISPATCH_PLAN_PROJECTS` |
| `dispatch.limit_hold_margin` | 10 | environment | `GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN` |
| `dispatch.limit_hold_rate` | 2 | environment | `GNOMONKIT_DISPATCH_LIMIT_HOLD_RATE` |
| `dispatch.limit_resume_stagger_minutes` | 10 | environment | `GNOMONKIT_DISPATCH_LIMIT_RESUME_STAGGER_MINUTES` |
| `dispatch.limit_resume_ceiling_pct` | 80 | environment | `GNOMONKIT_DISPATCH_LIMIT_RESUME_CEILING_PCT` |
| `dispatch.limit_resume_every_minutes` | 5 | environment | `GNOMONKIT_DISPATCH_LIMIT_RESUME_EVERY_MINUTES` |
| `dispatch.health_every_hours` | 4 | environment | `GNOMONKIT_DISPATCH_HEALTH_EVERY_HOURS` |
| `dispatch.health_max_replacements` | 4 | environment | `GNOMONKIT_DISPATCH_HEALTH_MAX_REPLACEMENTS` |
| `dispatch.budget_auto_raise_cap` | 0 | environment | `GNOMONKIT_DISPATCH_BUDGET_AUTO_RAISE_CAP` |
| `dispatch.stop_enforce` | True | environment | `GNOMONKIT_DISPATCH_STOP_ENFORCE` |
| `dispatch.trust_monitor` | True | environment | `GNOMONKIT_DISPATCH_TRUST_MONITOR` |
| `dispatch.login_watch` | True | environment | `GNOMONKIT_DISPATCH_LOGIN_WATCH` |
| `dispatch.login_warn_days` | 7 | environment | `GNOMONKIT_DISPATCH_LOGIN_WARN_DAYS` |
| `dispatch.login_urgent_days` | 2 | environment | `GNOMONKIT_DISPATCH_LOGIN_URGENT_DAYS` |
| `dispatch.stop_enforce_recheck_minutes` | 10 | environment | `GNOMONKIT_DISPATCH_STOP_ENFORCE_RECHECK_MINUTES` |
| `dispatch.stop_enforce_exempt_hours` | 4 | environment | `GNOMONKIT_DISPATCH_STOP_ENFORCE_EXEMPT_HOURS` |
| `dispatch.keep_working` | True | environment | `GNOMONKIT_DISPATCH_KEEP_WORKING` |
| `dispatch.keep_working_idle_minutes` | 15 | environment | `GNOMONKIT_DISPATCH_KEEP_WORKING_IDLE_MINUTES` |
| `dispatch.keep_working_sub_idle_minutes` | 30 | environment | `GNOMONKIT_DISPATCH_KEEP_WORKING_SUB_IDLE_MINUTES` |
| `dispatch.turn_end_remind_minutes` | 60 | environment | `GNOMONKIT_DISPATCH_TURN_END_REMIND_MINUTES` |
| `dispatch.start_rules` | (none) | environment | `GNOMONKIT_DISPATCH_START_RULES` |
| `dispatch.judge` | off | environment | `GNOMONKIT_DISPATCH_JUDGE` |
| `dispatch.judge_model` | (none) | environment | `GNOMONKIT_DISPATCH_JUDGE_MODEL` |
| `dispatch.health_timer` | True | environment | `GNOMONKIT_DISPATCH_HEALTH_TIMER` |
| `dispatch.usage_watch_timer` | True | environment | `GNOMONKIT_DISPATCH_USAGE_WATCH_TIMER` |
| `dispatch.route_command` | (none) | environment | `GNOMONKIT_DISPATCH_ROUTE_COMMAND` |
| `dispatch.wake_digest_command` | auto | environment | `GNOMONKIT_DISPATCH_WAKE_DIGEST_COMMAND` |
| `dispatch.wake_digest_min` | 3 | environment | `GNOMONKIT_DISPATCH_WAKE_DIGEST_MIN` |
| `dispatch.start_gap_seconds` | 45 | environment | `GNOMONKIT_DISPATCH_START_GAP_SECONDS` |
| `dispatch.start_burst_count` | 3 | environment | `GNOMONKIT_DISPATCH_START_BURST_COUNT` |
| `dispatch.start_burst_minutes` | 10 | environment | `GNOMONKIT_DISPATCH_START_BURST_MINUTES` |
| `dispatch.start_reserve_gb` | 1 | environment | `GNOMONKIT_DISPATCH_START_RESERVE_GB` |
| `dispatch.primary_keeps_background_commands` | True | environment | `GNOMONKIT_DISPATCH_PRIMARY_KEEPS_BACKGROUND_COMMANDS` |
| `dispatch.wake_classes` | decide,route,unsure | environment | `GNOMONKIT_DISPATCH_WAKE_CLASSES` |
| `dispatch.orchlog_wake_hours` | 4.0 | environment | `GNOMONKIT_DISPATCH_ORCHLOG_WAKE_HOURS` |
| `dispatch.watch_resend_hours` | 24.0 | environment | `GNOMONKIT_DISPATCH_WATCH_RESEND_HOURS` |
| `dispatch.watch_judge` | False | environment | `GNOMONKIT_DISPATCH_WATCH_JUDGE` |
| `dispatch.watch_timer` | True | environment | `GNOMONKIT_DISPATCH_WATCH_TIMER` |
| `dispatch.watch_judge_route` | auto | environment | `GNOMONKIT_DISPATCH_WATCH_JUDGE_ROUTE` |
| `dispatch.watch_judge_model` | claude-haiku-5-5 | environment | `GNOMONKIT_DISPATCH_WATCH_JUDGE_MODEL` |
| `dispatch.watch_judge_key_command` | (none) | environment | `GNOMONKIT_DISPATCH_WATCH_JUDGE_KEY_COMMAND` |
| `dispatch.watch_judge_pass_cap` | 10 | environment | `GNOMONKIT_DISPATCH_WATCH_JUDGE_PASS_CAP` |
| `dispatch.watch_judge_day_cap` | 200 | environment | `GNOMONKIT_DISPATCH_WATCH_JUDGE_DAY_CAP` |
| `dispatch.sub_remote_control` | follow | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.branch_limit` | 30 | advanced | onboarding step 4 on request; `profile set` |
| `dispatch.routine_settle` | True | environment | `GNOMONKIT_DISPATCH_ROUTINE_SETTLE` |
| `dispatch.digest_every_minutes` | 0 | environment | `GNOMONKIT_DISPATCH_DIGEST_EVERY_MINUTES` |
| `dispatch.routine_host` | (none) | environment | `GNOMONKIT_DISPATCH_ROUTINE_HOST` |
| `dispatch.routine_model` | haiku | environment | `GNOMONKIT_DISPATCH_ROUTINE_MODEL` |
| `dispatch.routine_runner` | session | environment | `GNOMONKIT_DISPATCH_ROUTINE_RUNNER` |
| `dispatch.owner_page_html` | (none) | environment | `GNOMONKIT_DISPATCH_OWNER_PAGE_HTML` |
| `dispatch.owner_page_artifact` | (none) | environment | `GNOMONKIT_DISPATCH_OWNER_PAGE_ARTIFACT` |
| `dispatch.drain_relay` | (none) | environment | `GNOMONKIT_DISPATCH_DRAIN_RELAY` |
| `dispatch.standing_headings` | standing, always, owner's orders, rules | environment | `GNOMONKIT_DISPATCH_STANDING_HEADINGS` |
| `dispatch.keep_branches` | main, master, dev, develop, test, sta... | environment | `GNOMONKIT_DISPATCH_KEEP_BRANCHES` |
| `dispatch.answers_ingest_count` | 8 | environment | `GNOMONKIT_DISPATCH_ANSWERS_INGEST_COUNT` |
| `dispatch.answers_ingest_sessions` | 4 | environment | `GNOMONKIT_DISPATCH_ANSWERS_INGEST_SESSIONS` |
| `dispatch.answers_ingest_unclear` | True | environment | `GNOMONKIT_DISPATCH_ANSWERS_INGEST_UNCLEAR` |
| `dispatch.answers_ingest_dependent` | True | environment | `GNOMONKIT_DISPATCH_ANSWERS_INGEST_DEPENDENT` |
| `dispatch.answers_ingest_start` | over | environment | `GNOMONKIT_DISPATCH_ANSWERS_INGEST_START` |
| `dispatch.answers_ingest_model` | (none) | environment | `GNOMONKIT_DISPATCH_ANSWERS_INGEST_MODEL` |
| `dispatch.alert_command` | (none) | environment | `GNOMONKIT_DISPATCH_ALERT_COMMAND` |
| `dispatch.backends` | (none) | environment | `GNOMONKIT_DISPATCH_BACKENDS` |
| `dispatch.hosts` | (none) | environment | `GNOMONKIT_DISPATCH_HOSTS` |
| `dispatch.beluga_home` | ~/.beluga | environment | `GNOMONKIT_DISPATCH_BELUGA_HOME` |
| `naming.primary` | {repo}:{task} | environment | `GNOMONKIT_NAMING_PRIMARY` |
| `naming.sub` | sub:{parent}/{task} | environment | `GNOMONKIT_NAMING_SUB` |
| `naming.prefix` | (none) | environment | `GNOMONKIT_NAMING_PREFIX` |
| `features.carryover` | True | environment | `GNOMONKIT_CARRYOVER` |
| `features.freshness` | True | environment | `GNOMONKIT_FRESHNESS` |
| `features.release_gap` | True | environment | `GNOMONKIT_RELEASE_GAP` |
| `features.trust_auto` | True | environment | `GNOMONKIT_TRUST_AUTO` |
| `features.page_nudge` | True | environment | `GNOMONKIT_PAGE_NUDGE` |
| `features.browser_nudge` | True | environment | `GNOMONKIT_BROWSER_NUDGE` |
| `features.session_names` | True | environment | `GNOMONKIT_SESSION_NAMES` |
| `features.owner_queue` | True | environment | `GNOMONKIT_OWNER_QUEUE` |
| `features.mcp_autostart` | True | environment | `GNOMONKIT_MCP_AUTOSTART` |
| `features.onboarding_offer` | True | environment | the board (Preferences) |
| `search.provider` | seltz | advanced | onboarding step 4 on request; `profile set` |
| `search.key_source` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `search.order` | builtin-first | advanced | onboarding step 4 on request; `profile set` |
| `search.max_results` | 5 | advanced | onboarding step 4 on request; `profile set` |
| `github.pace_max_wait` | 90 | environment | `GNOMONKIT_GH_PACE_MAX_WAIT` |
| `github.pace_priority_max_wait` | 600 | environment | `GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT` |
| `github.read_cache_seconds` | 60 | environment | `GNOMONKIT_GH_CACHE_SECONDS` |
| `github.list_cache_seconds` | 300 | environment | `GNOMONKIT_GH_LIST_CACHE_SECONDS` |
| `github.stable_cache_seconds` | 3600 | environment | `GNOMONKIT_GH_STABLE_CACHE_SECONDS` |
| `dispatch.paused_projects` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `delivery.ci_runner_projects` | (none) | advanced | onboarding step 4 on request; `profile set` |
| `acknowledged.disclaimer` | (none) | recorded | onboarding step 1 (the disclaimer) |
| `[store] grants` | (empty) | terminal | `setup security`, or the board |
| `[store] folder-trust` | (empty) | terminal | `setup security`, or the board |
| `[store] token-access` | (empty) | terminal | `setup security`, or the board |
| `[store] usage-allocation` | (empty) | environment | its own command or the board (`usage-allocation.toml`) |
| `[store] limit-orders` | (empty) | environment | its own command or the board (`usage-orders.json`) |
| `[store] week-picks` | (empty) | environment | its own command or the board (`week-picks.json`) |
| `[store] ci-runners` | (empty) | terminal | `setup security`, or the board |
| `[store] agent-jobs-cap` | (empty) | environment | its own command or the board (`agent-jobs-cap.toml`) |
<!-- onboarding-coverage:end -->
