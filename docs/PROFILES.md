# Profiles: one for you, one per machine

Gnomonkit's skills are written for everyone. What makes them fit *you* is a profile, read at the
start of every session, so you never have to repeat "I'm on Windows" or "give me numbered decisions".

There are two layers, because some things follow the person and some belong to the machine.

| Layer | Holds | Lives | Synced |
|---|---|---|---|
| **Personal profile** | how you like to work: how decisions are presented, reply length, when to ask first, PRs and tests, what always needs your confirmation | `~/.gnomonkit/personal.toml`, or a file in your private overlay | only if you keep it in an overlay |
| **Machine profile** | what this machine is: OS, the shell commands should be written for, GPU, and whether it is a personal or a work machine | `~/.gnomonkit/machine.toml` | **never**, created once per machine |

## No overlay needed

First-run setup (see [Getting started](ONBOARDING.md#first-run-setup)) writes your answers to
`~/.gnomonkit/personal.toml`. That is all a personal profile needs. If you keep a private overlay
repo, point the core plugin's `personal_profile` setting at a file in it (for example
`profile/personal.toml`) and the same profile follows you to every machine. [OVERLAY.md](OVERLAY.md)
explains how to make one; `gnomonkit overlay link` prints the setting for it.

The personal profile is read from the first of these that is set:

1. the core plugin's `personal_profile` setting;
2. the `GNOMONKIT_PERSONAL_PROFILE` environment variable;
3. `~/.gnomonkit/personal.toml` (`GNOMONKIT_HOME` moves the `~/.gnomonkit` folder).

## Seeing and changing it

Ask Claude ("change my preferences", "what can I set") or run the `gnomonkit` command yourself:

```text
gnomonkit profile show                  # every setting: value, default, where it comes from, choices
gnomonkit profile set communication.reply_length=short
gnomonkit profile set communication.decisions=prose delivery.prs=direct-ok
gnomonkit profile unset delivery.prs    # back to the default
```

Without the launcher on your PATH, run `python "<core>/gnomonkit.py"` instead of `gnomonkit`, where
`<core>` is the core plugin's install folder (Claude prints the full command when it needs one).

`profile set` checks every value first. On a bad value it prints the valid choices, exits 2 and
writes nothing. Otherwise it saves the old file as `personal.toml.bak` and writes the new one in a
fixed layout: tables in schema order, then any keys Gnomonkit doesn't know (kept, never dropped).
Comments are not kept; the `.bak` holds the previous version. `machine.shell` and `machine.kind`
are written to the machine profile and `plan.label`, `plan.monthly_usd`, `plan.bill_day` and `plan.api_credit_usd`
to the plan status file (`~/.gnomonkit/plan-status.json`, the same values `gnomonkit plan set` writes; see
[PLAN-STATUS.md](PLAN-STATUS.md)). A plan name or price change adds an entry to its history, which the
effectiveness collector prices plan dollars by. `--file PATH` works on another profile file.

## Precedence

What you say in the session > machine profile > personal profile > Gnomonkit defaults.

So if your personal profile says `shell = "powershell"` but you're on your Linux laptop today, the
laptop's machine profile (`shell = "bash"`) wins there, and only there.

`machine.kind` lives only in the machine profile, never in the personal one: one person can have a
personal machine and a work machine, and a personal profile synced from one must not decide it for
the other. A `kind` in the personal profile is ignored.

Six settings are also plugin settings (`claude plugin configure core@gnomonkit`). For those, the
plugin setting wins, then its `GNOMONKIT_` environment variable, then the profile, then the default:

| Plugin setting | Environment | Profile key |
|---|---|---|
| `context_budget` | `GNOMONKIT_CONTEXT_BUDGET` | `context.context_budget` |
| `max_compactions` | `GNOMONKIT_MAX_COMPACTIONS` | `context.max_compactions` |
| `manual_compactions` | `GNOMONKIT_MANUAL_COMPACTIONS` | `context.manual_compactions` |
| (none) | `GNOMONKIT_AUTO_HANDOFF` | `context.auto_handoff` |
| (none) | `GNOMONKIT_HARD_LINE` | `context.hard_line` |
| (none) | `GNOMONKIT_ORCHESTRATOR_START` | `context.orchestrator_start` |
| `scratch_root` | `GNOMONKIT_SCRATCH_ROOT` | `paths.scratch_root` |
| `corrections_repo` | `GNOMONKIT_CORRECTIONS_REPO` | `corrections.repo` |
| `work_repo` | `GNOMONKIT_WORK_REPO` | `work.repo` |

`profile show` names the source of each value, so a profile value that a plugin setting overrides
is easy to spot.

## The first session on a new machine

1. The session-start hook finds no machine profile.
2. It **detects** what it can: operating system, which shells exist, GPU.
3. It **asks only what it can't detect**, once, in one message. For example: *"This Windows machine
   has PowerShell and Git Bash. Which should commands be written for? And is this a personal or a
   work machine?"* "Rather not say" is saved as `unknown`, which counts as a work machine and stops
   the question coming back.
4. It saves the answers to `~/.gnomonkit/machine.toml`. That file never leaves the machine.

So a second machine is asked too, even when its personal profile came from the first. A machine
profile saved before the kind existed gets that one question at the next session start. Sessions
with `GNOMONKIT_NO_ONBOARDING` set, which nobody may be watching, get no machine questions.

## Every session after that

Both profiles load silently and are injected as a short fact block, one line per value you set.
Each session also re-detects the cheap facts (OS, shell present). If they no longer match the saved
file, the agent **asks before updating** rather than working from stale settings. A personal profile
that can't be read is noted in one line and the defaults apply; `gnomonkit profile show` says what is
wrong with it.

## The memory backend

What Gnomonkit points you at for memory depends on the machine's kind.

- **Personal machine:** when MemPalace isn't set up, first-run setup and `gnomonkit setup status`
  recommend [MemPalace](https://github.com/MemPalace/mempalace), an open-source memory (MIT licence)
  that keeps past conversations as verbatim text and finds them again with semantic search, through
  an MCP server. Its README has the install and verify steps. Its README says nothing leaves the
  machine unless you opt in; the opt-ins it lists are a remote embedding endpoint, a storage backend
  on a server, a shared hub other machines connect to, and release checks that contact PyPI. It also
  downloads its embedding model the first time it needs one. **Gnomonkit never installs it.**
- **Work machine, or a kind that is unknown or not set:** the built-in local history index is the
  default, and MemPalace is not mentioned.

MemPalace counts as *installed* when a `mempalace` executable is on PATH, and as *set up* when Claude
Code has an MCP server whose name or command line contains "mempalace": in `.claude.json`
(`CLAUDE_CONFIG_DIR`, else `~/.claude.json`; the top level and every project), in a `.mcp.json` in
the folder or at its repository root, or from an installed plugin. Hooks are not looked at. The
answer is kept for an hour in `~/.gnomonkit/memory-backend.json` (changing `memory.backends` makes
it look again).

**Another memory tool** takes the same slot once you name it: `memory.backends` lists words that
mark an MCP server as a memory backend, matched like "mempalace" against the server's name, command,
arguments and URL in any case. For a server registered as `notes-memory`:

```text
gnomonkit profile set memory.backends=notes-memory
```

With MemPalace or a named tool installed or set up, Gnomonkit's own history index and lessons stay off unless you
turn them on: `memory.history` and `memory.lessons` default to `auto`, which is off on such a
machine and on anywhere else, whatever its kind. `on` or `off` in the profile, or
`GNOMONKIT_HISTORY` / `GNOMONKIT_LESSONS` in the environment, overrides it
([HISTORY.md](HISTORY.md#on-off-or-auto)).

## A project's own tooling

Your profile says how you work; a project says what it works with. A project commits a `tooling`
table in `.claude/gnomonkit-skills.json` (the file that already holds its skill overrides, found by
walking up from the working folder to the repository root), and the skills follow it instead of
their generic GitHub steps:

```json
{"tooling": {"work_items": "an external tracker; read one with `tracker show N`",
             "pull_requests": "`make pr`", "commits": "type(scope): subject"}}
```

Session start lists every entry under PROJECT TOOLING; the skill router adds the entries that bear on
a skill to that skill's suggestion. Each value is one line of text (a command, a convention, or a
pointer to a doc), up to 300 characters; at most 20 keys are read, and a key outside the table below
is still shown at session start. A missing or malformed file declares nothing.

| Key | What it declares | Skills that defer to it |
|---|---|---|
| `work_items` | where the project's work items live and how to read and update them | work-items, session-close |
| `pull_requests` | the command or route that opens and merges a pull request | ship-through-prs, merge-guidance, stacked-pr-conflicts |
| `commits` | the commit message convention | ship-through-prs, diff-review |
| `branches` | the branch naming scheme | ship-through-prs |
| `worktrees` | the command that makes a worktree | folder-placement, local-cleanup |
| `scratch` | the project's own scratch area | folder-placement |
| `package_manager` | the package manager (and how its version is pinned) | package-manager-pinning, update-discipline |
| `tests` | the test command | verify-before-asserting, agent-shell-traps |
| `ci` | the CI system and how to read its results | preemptive-env-audit, ship-through-prs |
| `memory` | the project's memory or history tool | history-recall |
| `contributors` | whether every contributor loads the plugin; when not, local copies of central rules stay authoritative | central-rules-sync, claude-project-format |

## Cloud and web sessions

They can't see your machine. The hook uses what it detects in that environment and skips the
machine file. First-run setup is never offered there.

## Other agents (Codex, Gemini CLI, Cursor…)

Several now have hooks of their own ([OTHER-AGENTS.md](OTHER-AGENTS.md)), but the profile is not ported, so for now it reaches only Claude Code.

## Settings

The default set is what first-run setup asks, in one message; advanced is offered after it.

| Key | Set | Choices | Default |
|---|---|---|---|
| `communication.decisions` | default | numbered, prose | numbered |
| `communication.reply_length` | default | short, normal, detailed | normal |
| `working.ask_before_acting` | default | always, risky, rarely | risky |
| `working.remote` | default | yes, no | no |
| `context.context_budget` | default | tokens, 0 = off | 250000 |
| `context.orchestrator_budget` | default | tokens an orchestrating primary hands off at; only ever lower than `context_budget`, 0 = the ordinary budget; the project's `GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET` wins | 150000 |
| `context.max_compactions` | default | automatic compactions, 0 = off | 2 |
| `context.manual_compactions` | default | your own /compact runs allowed after that | 1 |
| `context.auto_handoff` | advanced | yes, no: when a primary past its budget has not handed off three prompts later, dispatch starts its successor from the handoff file it wrote | yes |
| `context.hard_line` | advanced | tokens: a primary past its budget hands off at the next task boundary, and past this line at once; 0 = automatic (30% over the budget, under the compaction window when known) | 0 |
| `context.orchestrator_start` | advanced | lean, full: lean leaves the skill routing map and the unpinned always-load lessons out of the orchestrating primary's start | lean |
| `machine.shell` | default | the shells found on this machine (asked only when there are several) | the only one found |
| `machine.kind` | default | personal, work, unknown (rather not say; counts as work) | not set: asked once per machine |
| `delivery.commit_email` | default | noreply, any | noreply |
| `delivery.prs` | default | always, direct-ok | always |
| `delivery.test_style` | default | test-first, tests-after, match-repo | match-repo |
| `delivery.merge` | default | agent (the agent merges its own pull request once it is green), ask (it asks you first, every time), ask-for (it merges its own, except those matching `merge_ask_for`) | agent |
| `safety.always_confirm` | default | a list, items separated by commas | deleting data, force-pushes and history rewrites, publishing anything |
| `memory.lessons` | default | auto, on, off: lessons from your history at session start, per prompt and before a file's first edit ([HISTORY.md](HISTORY.md)); auto is off when MemPalace is set up here and on otherwise ([HISTORY.md](HISTORY.md#on-off-or-auto)); `GNOMONKIT_LESSONS` overrides it | auto |
| `orchestrator.mode` | default | off, claude, api, ollama: a model reads the last few messages and suggests skills (interjector plugin; see its README) | off |
| `communication.explanation_level` | advanced | brief, standard, teach | standard |
| `working.subagents` | advanced | sparing, normal, liberal | normal |
| `dispatch.primary_client` | advanced | any, terminal, vscode | any |
| `dispatch.primary_model` | advanced | a Claude Code model alias or id that a primary dispatch starts runs on; unset, a handoff keeps the retiring primary's model and other starts use your own default | (unset) |
| `dispatch.cleanup` | advanced | off, safe, ask: what happens to what a finished sub leaves behind (its worktree, branch, scratch folders, the interjector's notes). off only reports it; safe removes what is clean and merged by itself (folders to the holding area, restorable) and hands unfinished work to the project's primary; ask lists it for you to approve. `dispatch.py close` and `sweep --apply` act whatever it says ([session cleanup](../plugins/interjector/README.md#session-cleanup)) | safe |
| `dispatch.branch_limit` | advanced | how many branches a project may hold (local or on origin, the default branch left out) before the close-out pass names it (a `branch-count` finding; every project's counts are on the board's Branches section). 0 turns the finding off | 30 |
| `dispatch.paused_projects` | advanced | folder names (a worktree `<name>.worktrees/...` counts as `<name>`) or absolute folders: no session in them is resumed after a usage limit, `dispatch.py poll` does not report them, and a planning session puts them last. `profile set dispatch.paused_projects=a,b` replaces the whole list; `paused set FOLDER on|off` (the board's pause action, or the owner at a terminal) changes one project, logged with Undo in `gnomonkit switches` | (none) |
| `dispatch.health_every_hours` | advanced | Hours between session health checks (`dispatch.py health-check`); the orchestrator's poll runs it when due and wakes only on a new finding | 4 |
| `dispatch.health_max_replacements` | advanced | Replacements of a project's primary in a day before the health check reports it | 4 |
| `dispatch.health_timer` | advanced | true, false: the poll registers the health check's own timer, so it runs (and finds a stopped poller) while no poll does | true |
| `dispatch.usage_watch_timer` | advanced | true, false: the poll registers the usage watch's own timer once an owner ceiling is set, so stop enforcement and its re-checks run while no poll does | true |
| `dispatch.stop_enforce` | advanced | true, false: while a usage stop is in force, every running session is told once to finish up and one that keeps working is stopped (`dispatch.py stop-enforce`) | true |
| `dispatch.stop_enforce_recheck_minutes` | advanced | minutes between the checks of a session still busy after the finish-up message; two busy checks in a row with new tool activity or a new queued job stop it | 10 |
| `dispatch.stop_enforce_exempt_hours` | advanced | hours a stop exemption (`stop-enforce --exempt`) lasts when no `--hours` is given | 4 |
| `dispatch.keep_working` | advanced | true, false: the tick (`dispatch.py poll`, or `keep-working` by hand) prompts an idle background primary that has startable work (once per item, once an hour) and nudges an idle sub once, then reports it to its parent; never a session at a permission prompt, asking the owner something, paused or under a usage stop | true |
| `dispatch.keep_working_idle_minutes` | advanced | minutes a primary with startable work must be idle before the tick prompts it | 15 |
| `dispatch.keep_working_sub_idle_minutes` | advanced | minutes a sub must be idle (no `done`, no question) before its one nudge, and again after it before it is reported to its parent | 30 |
| `dispatch.wake_classes` | advanced | a comma list of decide, route, bookkeeping, info, unsure, heartbeat (or all, none): the finding classes that end the orchestrator's `dispatch.py poll` with a WAKE line (each WAKE exit costs a model turn) and that the detached watcher (`dispatch.py watch`) messages to the orchestrator; the rest go to the digest. `poll --wake` / `watch --wake` override it for one run | decide,route,unsure |
| `dispatch.orchlog_wake_hours` | advanced | hours one of the orchestrator's own work-log lines must be past its check before it wakes the orchestrator (or is messaged), at most once a day per line; before that, and for lines whose ball is with someone else, it waits in the digest and the work log's overdue list | 4 |
| `dispatch.watch_resend_hours` | advanced | hours after which the detached watcher messages a finding it already sent again, if it still stands (0: never) | 24 |
| `dispatch.watch_judge` | advanced | true, false: the detached watcher asks its secretary (the route `dispatch.watch_judge_route` names) whether a finding no rule classes (`unsure`) is routine; only an exact routine answer keeps it in the digest, anything else (no route, an error, a timeout, a refusal, a cap reached) messages the orchestrator. A route is used only after its trial passed on this machine (`dispatch.py watch --trial`); until then, and when off, rules alone decide | false |
| `dispatch.watch_judge_route` | advanced | auto, api, headless, local, off: the secretary's route. auto: api when `dispatch.watch_judge_key_command` is set and the plan status file does not say the plan has no API credit, else off; auto never picks headless or local. api: one Messages API call per finding with the key the key command prints. headless: one non-interactive call of the coding tool on your own plan's login; explicit opt-in only, it counts against the plan's usage limits, and read the vendor's terms on automated use of a subscription login first. local: the local agent of `dispatch.wake_digest_command` | auto |
| `dispatch.watch_judge_model` | advanced | a model name: the model the secretary asks on the api and headless routes (a new model needs its own trial) | claude-haiku-5-5 |
| `dispatch.watch_judge_key_command` | advanced | a command line or a JSON list (program and arguments, no shell) that prints the API key for the api route, run at each call (a secret-store read); its output is never written anywhere. The key is never read from the coding tool's own environment variable. Empty: no api route | empty |
| `dispatch.watch_judge_pass_cap` | advanced | the most findings the secretary judges in one watcher pass; the rest are told unjudged | 10 |
| `dispatch.watch_judge_day_cap` | advanced | the most calls the secretary makes in one day (counted in `dispatch/judge-usage.json`); past it, and while the counter cannot be read or written, findings are told unjudged. 0: judge nothing (every unsure finding is told) | 200 |
| `dispatch.watch_timer` | advanced | true, false: register the detached watcher's own timer (every five minutes) once an orchestrator project is set, so the checks run with no session polling (`dispatch.py watch --install` by hand) | true |
| `dispatch.sub_remote_control` | advanced | follow, off: whether the subs dispatch starts get Remote Control. `follow` does what Claude Code's `remoteControlAtStartup` says (each such sub leaves an offline entry in the Claude app's list once it is removed, which only a person can archive); `off` starts subs without it, so they make no entry. Primaries are not affected | follow |
| `dispatch.turn_end_remind_minutes` | advanced | minutes between the turn-end nudge's non-blocking reminders to a background primary whose subs still run and that has nothing startable (it holds a turn end only when the tick knows startable work for it) | 60 |
| `orchestrator.model` | advanced | a model name; empty uses Haiku for claude and api, and is required for ollama | empty |
| `plan.label` | advanced | text, up to 60 characters: your Claude plan's name (plan status file; asked once at onboarding) | not set (unknown) |
| `plan.monthly_usd` | advanced | a number: what the plan costs a month in USD (plan status file) | not set (from the plan table when the name is in it) |
| `plan.bill_day` | advanced | whole number 1-31: the day of the month you are billed; the next bill date and the credit cycle are counted from it (plan status file; asked once at onboarding) | not set (unknown) |
| `plan.api_credit_usd` | advanced | a number: the API credit the plan includes each cycle in USD, 0 for none (plan status file) | not set (unknown: never taken from a table) |
| `delivery.ci` | advanced | self-hosted, hosted, none | not set |
| `delivery.ci_runner_label` | advanced | text, when `ci` is self-hosted | not set |
| `delivery.ci_runner_projects` | advanced | list of project folders or names that may use CI runners; anywhere else the CI-runner guard refuses, and an agent can only file `gnomonkit ci request` for you to answer with `gnomonkit ci allow` or `deny` (the plugin option `ci_runner_projects` wins; you set it in a terminal, an agent cannot) | not set (the guard is off) |
| `delivery.hosted_minutes_budget` | advanced | whole number, when `ci` is hosted; with shares set, what they leave of it is the pool for projects without one | not set |
| `delivery.hosted_ci_account` | advanced | the account hosted CI is billed to: a user name, or `org:<name>` | not set |
| `delivery.hosted_ci_shares` | advanced | list of `<repository>=<minutes>`: each project's reserved hosted CI minutes a month; past it the CI-runner guard refuses its new hosted runs (you set it in a terminal, an agent cannot) | not set (off) |
| `delivery.hosted_ci_warn_pct` | advanced | whole number, percent of a share from which the project's sessions are warned | 80 |
| `delivery.merge_ask_for` | advanced | a list, when `merge` is ask-for: path globs (`docs/**`, `*.lock`) a pull request's changed files are matched against, and `label:<name>` for a pull request label | none |
| `code.style` | advanced | one short line of text, up to 200 characters | not set |
| `paths.scratch_root` | advanced | a folder, not a drive root | `~/.gnomonkit/scratch` |
| `alerts.destination` | advanced | slack, email, none | not set |
| `alerts.issues_only` | advanced | true, false | false |
| `corrections.repo` | advanced | a PRIVATE GitHub repo, `owner/name`, or an Azure DevOps project, `dev.azure.com/org/project` | not set |
| `memory.history` | advanced | auto, on, off: Gnomonkit's own history index (the session-start refresh and `history index`); auto is off when MemPalace is set up here and on otherwise ([HISTORY.md](HISTORY.md#on-off-or-auto)); `GNOMONKIT_HISTORY` overrides it | auto |
| `memory.backends` | advanced | words that mark an MCP server as another memory tool, so `auto` turns Gnomonkit's own history index and lessons off where it is set up, as for MemPalace ([the memory backend](#the-memory-backend)) | none |
| `memory.exclude_projects` | advanced | a list of project names or folders the history index never reads ([HISTORY.md](HISTORY.md)) | none |
| `memory.history_keep_days` | advanced | whole number of days the history index keeps; older rows go at each index run, 0 keeps them all ([HISTORY.md](HISTORY.md#how-much-it-keeps)) | 365 |
| `memory.history_max_mb` | advanced | whole number of MB the history index may hold; past it the oldest days go, 0 is no cap ([HISTORY.md](HISTORY.md#how-much-it-keeps)) | 1024 |
| `work.repo` | advanced | a PRIVATE GitHub repo, `owner/name`, or an Azure DevOps project, `dev.azure.com/org/project`, for work items that cross projects | not set |
| `ado.work_item_type` | advanced | the Azure DevOps work item type to file; by default one the project has (Issue, Task, User Story, ...) | not set |
| `ado.closed_state` | advanced | the Azure DevOps state that means done; by default the project's first Completed state | not set |
| `work.allow_public` | advanced | a list of public repos (`owner/name`) where work items may still be kept | none |
| `projects.reference_repo` | advanced | a GitHub repo, `owner/name`, that `gnomonkit project new` copies from ([PROJECTS.md](PROJECTS.md)) | not set |
| `projects.root` | advanced | a folder (not a drive root) where project clones live | not set |
| `projects.repos` | advanced | a list of repos (`owner/name`) that `gnomonkit project sync --all` keeps cloned | none |
| `ram.commit_floor_gb` | advanced | GB of free commit below which `gnomonkit ram` warns and `ram --health` fails (Windows; [RAM.md](RAM.md#commit-charge)); 0 turns the warning off; `GNOMONKIT_RAM_COMMIT_FLOOR_GB` overrides it | 4 |
| `ram.watch_minutes` | advanced | Minutes between memory watch passes (`gnomonkit ramwatch`, [RAM.md](RAM.md#the-memory-watch)); the task takes a new value at `ramwatch install` | 5 |
| `ram.trim_used_pct` | advanced | Physical memory in use, in percent, at which the memory watch trims; 0 never trims; `GNOMONKIT_RAM_TRIM_USED_PCT` overrides it | 85 |
| `ram.commit_hold_pct` | advanced | Commit charge, in percent of its limit, at which heavy jobs hold (the `ram.commit_floor_gb` floor holds them too); 0 turns it off; `GNOMONKIT_RAM_COMMIT_HOLD_PCT` overrides it | 92 |
| `ram.trim_steps` | advanced | What a trim empties, in order: `working_sets`, `modified`, `standby`, `standby_low` | working_sets, modified, standby |
| `ram.trim_cooldown_minutes` | advanced | Minutes between two trims by the memory watch | 15 |
| `ram.alert_cooldown_minutes` | advanced | Minutes between two memory alerts (sent only when a trim did not help) | 60 |
| `ram.reap` | advanced | Leftover helper processes the memory watch finds: `off`, `dry-run` (logged to `ram/reap.jsonl`, never stopped) or `on` | dry-run |
| `ram.reap_names` | advanced | Process names the memory watch may stop once provably left over (worktree gone, or parent gone and a helper by its command line) | flutter_tester, dart, dartaotruntime, node |
| `ram.reap_min_age_minutes` | advanced | Minutes a process must have run before the memory watch may stop it | 30 |
| `ram.worktree_roots` | advanced | Folders holding worktrees, besides `.claude/worktrees` | none |
| `ram.game_processes` | advanced | Process names that turn game mode on while they run | none |
| `ram.explain_margin_points` | advanced | Percentage points under the commit hold line from which the memory watch records why commit is high (the breakdown) | 5 |
| `ram.explain_large_gb` | advanced | GB of commit no process holds, or of kernel pool, from which the breakdown also records the pool's top tags (0 = never) | 4 |
| `ram.trim_overdue_hours` | advanced | Hours over a memory line with no trim after which the watch reports it (0 = off) | 24 |
| `ram.history_minutes` | advanced | Minutes between samples in the memory watch's rolling history (`ram/history.jsonl`; 0 = no history) | 5 |
| `ram.history_keep_hours` | advanced | Hours of memory history the watch keeps | 168 |
| `ram.growth_alert_gb_per_hour` | advanced | GB per hour at which a steadily growing program, pool tag or unheld remainder raises an alert before the commit line (0 = off) | 1 |
| `ram.growth_alert_share_pct` | advanced | Percent of the commit limit one climber may take in an hour before the watch alerts (0 = off) | 5 |
| `ram.burst_jump_points` | advanced | Percentage points physical memory or commit may rise between two watch passes before the watch records who the top growers are (0 = only over a line or an alert) | 8 |
| `ram.burst_cooldown_minutes` | advanced | Minutes between two burst records (an alert always records) | 10 |
| `ram.burst_groups` | advanced | Programs a burst record names, biggest first | 5 |
| `ram.burst_procs` | advanced | Processes a burst record lists per program, biggest first | 3 |
| `game.detect_load` | advanced | Game mode turns on while one process (the foreground one, or one installed in a game library) holds sustained high GPU or CPU use | true |
| `game.load_gpu_pct` | advanced | GPU use in percent one process must hold for game mode (0 = ignore the GPU) | 40 |
| `game.load_cpu_pct` | advanced | Share of the whole CPU in percent one process must hold for game mode (0 = ignore the CPU) | 25 |
| `game.load_window_seconds` | advanced | Seconds the load must hold before game mode turns on | 60 |
| `game.load_ignore` | advanced | Process names whose load never counts as play (browsers and players showing video, local model runtimes, the agents' own tools) | chrome, msedge, firefox, brave, opera, vivaldi, vlc, mpv, obs64, ollama, llama-server, lms, python, pythonw, node, claude, git, dwm, code |
| `game.window_alone_counts` | advanced | A full-screen window, or a launcher's running-game report, turns game mode on without any load (off: a window alone is never play) | false |
| `game.detect_libraries` | advanced | Game mode turns on while a program installed in a launcher's game library runs (Steam, Epic and Xbox app folders, found with nothing set) | true |
| `game.library_roots` | advanced | More folders whose running programs count as play | (none) |
| `game.unload_models` | advanced | During game mode, unload the models a local model server holds on the GPU (skipped quietly when no server runs) | true |
| `game.model_server` | advanced | Address of the local Ollama-style model server game mode unloads (empty = none) | http://127.0.0.1:11434 |
| `game.detect_fullscreen` | advanced | Game mode turns on while the foreground app fills its whole screen (exclusive or borderless) | true |
| `game.fullscreen_ignore` | advanced | Process names whose full screen never counts as play | explorer, lockapp, searchhost, shellexperiencehost, startmenuexperiencehost, steamwebhelper, steamservice, epicwebhelper, epicgameslauncher, eadesktop, eabackgroundservice, ubisoftconnect, galaxyclient, riotclientservices, riotclientux, riotclientuxrender, battle.net, overwolf |
| `game.launchers` | advanced | Launchers whose running-game report turns game mode on (built in: steam) | steam |
| `game.linger_minutes` | advanced | Minutes game mode stays on after play was last seen | 10 |
| `game.local_models` | advanced | What a local-model call from a shipped path does while game mode is on: skip it, or run on the CPU only (never on the GPU) | skip |
| `game.window_jobs` | advanced | wait or hidden: during play a window job that runs on your screen (hidden desktop off or unavailable off Windows, or `--screen`) waits until play ends, or runs hidden by the project's recipe | wait |
| `game.memory_share_pct` | advanced | During play the heavy-job queue's jobs together stay within this share of physical memory | 30 |
| `game.heavy_slots` | advanced | Heavy queue jobs that may run at once during play (0 = the normal slot count); jobs run at below-normal priority | 1 |
| `game.session_throttle` | advanced | During play every process in an agent session's tree (language servers, helpers, tools run outside the queue) drops to below-normal priority and keeps off the cores left to the game; back to normal when play ends | true |
| `game.cores_for_game` | advanced | Logical processors the session throttle leaves to the game (-1 = a quarter of them, at least 2; 0 = priority only) | -1 |
| `game.session_names` | advanced | Process names that also count as an agent session for the session throttle (agent tools with no Claude Code session record) | |
| `game.throttle_never` | advanced | Process names the session throttle never touches, nor anything they start unless an agent session runs below them (system, audio, input, game launcher and stream host processes) | system, smss, csrss, ... steam, sunshine, obs64, ... tabtip |
| `ram.vm_cpu` | advanced | Read the CPU virtual machines use from the hypervisor counters on every memory watch pass (one short read; "not measured" where the counters do not exist) | true |
| `game.vm_cpu_pct` | advanced | When play starts, a virtual machine using more than this percent of the host CPU is reported as a finding and capped by the two commands below (0 = off) | 25 |
| `game.vm_throttle_command` | advanced | Command that caps a busy virtual machine during play; `{vm}` is its name (empty: report only) | |
| `game.vm_undo_command` | advanced | Command that lifts the cap, run when play ends (or by `ramwatch game vm-release`); without it no cap is applied | |
| `game.window_kinds` | advanced | Queue job kinds that show a window | drive, emulator |
| `game.gpu_commands` | advanced | Words that mark a command as using the GPU: the queue holds it while the user plays, like `--gpu` and `--kind gpu` jobs | ollama run, ollama serve, llama-server, llama-cli, -hwaccel cuda, *_nvenc |
| `game.window_commands` | advanced | Words that mark a command as window-showing, for the queue and the game-mode guard | flutter run, flutter drive, flutter emulators --launch, emulator -avd, --headed, Start-Process, playwright codegen, playwright open, electron . |
| `game.report_hours` | advanced | Hours after play ends that the board and `dispatch.py list` show which held jobs started | 4 |
| `ram.log_keep` | advanced | Samples the memory watch log keeps (`ram/watch.jsonl`) | 2000 |
| `queue.floor_gb` | advanced | GB of free memory a heavy job may not take the machine under (`gnomonkit queue`, [QUEUE.md](QUEUE.md)); not set: `ram.commit_floor_gb`; 0 turns the memory gate off; `GNOMONKIT_QUEUE_FLOOR_GB` overrides it | not set |
| `queue.heavy_slots` | advanced | heavy jobs that may run at once on this machine; 0 = no limit; `GNOMONKIT_QUEUE_HEAVY_SLOTS` overrides it | 2 |
| `queue.estimates` | advanced | a list of `kind=GB`: the usual memory of each `--kind` | `test=4`, `build=6`, `emulator=6`, `drive=4`, `agent=1`, `light=0.5` |
| `queue.default_gb` | advanced | estimate for a job with no `--est` and no known kind | 2 |
| `queue.poll_seconds` | advanced | seconds between a waiting job's looks at the queue; `GNOMONKIT_QUEUE_POLL_SECONDS` overrides it | 15 |
| `notices.whats_new` | advanced | what is new after an update, told once at the next session start: all, attention (only behaviour changes, new refusals, steps you must take, and new settings to choose) or off; `GNOMONKIT_WHATS_NEW=off` silences it for one environment | all |
| `notices.tool_notes_max` | advanced | whole number: the most rule notes the hooks add to tool calls in one session (the skill router's rule lines, the lessons that name a file); each is shown once, the last one admitted says the cap is reached, and refusals, guard blocks and guard notes are never capped; 0 is no cap | 12 |
| `queue.settle_seconds` | advanced | seconds a just-started job's estimate stays reserved, before it has allocated | 120 |
| `queue.alone_after_minutes` | advanced | minutes after which the first job in an otherwise idle queue starts at the floor, its estimate aside | 10 |
| `queue.max_wait_minutes` | advanced | minutes after which a waiting job ranks with the top tier, so every project works through; 0 = never | 30 |
| `queue.lease_minutes` | advanced | minutes a turn taken with `queue acquire` and no `--pid` is held | 120 |
| `queue.log_keep` | advanced | finished jobs the queue log (`queue/log.jsonl`) keeps, for history and dashboards | 2000 |
| `queue.plan_ceiling_pct` | advanced | plan limit window percent at which new agent work (`--usage`, `--kind agent`) waits; 0 = off; `GNOMONKIT_QUEUE_PLAN_CEILING_PCT` overrides it | 90 |
| `queue.hidden_desktop` | advanced | all, window, off: which queued jobs run on the agents' hidden desktop (Windows), where their windows never reach your screen; `GNOMONKIT_HIDDEN_DESKTOP=off` overrides | all |
| `queue.stopped_running` | advanced | finish, cancel: a running job of a session stop enforcement stopped finishes, or is cancelled; its waiting jobs are always cancelled | finish |
| `plan_session.projects` | advanced | a list of project folders a planning session covers (`gnomonkit plan-session agenda`); none: the folders with a usage share, else the current folder | none |
| `plan_session.paused_mode` | advanced | `last`: paused projects (the dispatch setting `paused_projects`) come last with one question; `omit`: they are left out | `last` |
| `plan_session.max_questions` | advanced | questions per project, 2 to 5 (always one about the next feature) | 5 |
| `plan_session.followups` | advanced | follow-up questions the meeting page may ask after an answer, 0 to 2; 0 turns them off | 1 |
| `plan_session.voice` | advanced | the voice the meeting page reads questions in: `buttery`, `airy`, `glassy` or `rounded` | `buttery` |
| `plan_session.speak` | advanced | the meeting page reads each question aloud where the device can | true |
| `plan_session.since_days` | advanced | days of shipped work the first session looks back over (later ones start at the last session) | 14 |
| `plan_session.speakers` | advanced | your name as meeting transcripts write it, for `plan-session outcome --transcript` | none |
| `journal.planning_every_hours` | advanced | hours between a project's planning passes; the tick asks its running primary to plan when one is due (docs/JOURNAL.md); 0 turns it off | 24 |
| `orch.check_hours` | advanced | hours until a new orchestrator work-log line is due a check when `gnomonkit orch add` gets no `--check`; the tick lists lines past their check (docs/ORCH-LOG.md) | 24 |
| `journal.silent_hours` | advanced | hours a session may work in a day with nothing written to the activity journal before the tick reports it | 3 |
| `browser.plugins` | advanced | a list of browser automation plugins (`name@marketplace`); when a task needs a browser and none of them is enabled for the project, the session is given the local-scope enable command for the first one installed ([RAM.md](RAM.md#browser-automation-on-only-in-the-projects-that-use-it)) | `playwright@claude-plugins-official` |
| `work.stale_hours` | advanced | hours with no comment before a claimed work item shows as stale | 24 |
| `blocks.interlock` | advanced | keep, warn, off: the destructive-command interlock; keep blocks, warn tells Claude without blocking; `GNOMONKIT_INTERLOCK=off` overrides; set only in a terminal (`gnomonkit blocks setup`) | keep |
| `blocks.heredoc` | advanced | keep, warn, off: the heredoc guard; `GNOMONKIT_HEREDOC_GUARD=off` overrides; terminal only | keep |
| `blocks.game_mode` | advanced | keep, warn, off: the game-mode window guard; `GNOMONKIT_GAME_GUARD=off` overrides; on the board's guard switches | keep |
| `blocks.history_check` | advanced | keep, warn, off: holding a question to you that your history answers; `GNOMONKIT_HISTORY_SEARCH=off` overrides; terminal only | keep |
| `blocks.reply_check` | advanced | keep, off: the reply check that holds a turn ending on decisions; `GNOMONKIT_REPLY_CHECK=off` overrides; terminal only | keep |
| `blocks.turn_end_nudge` | advanced | keep, off: holding the turn of a background primary that ends it while its subs still run and the tick knows startable work for it (otherwise at most a reminder every `dispatch.turn_end_remind_minutes`, never a hold; it needs `dispatch.keep_working`, and the orchestrator is never held: the poll wakes it); `GNOMONKIT_DISPATCH_TURN_END_NUDGE=off` or `dispatch.turn_end_nudge = false` also turn it off; terminal only | keep |
| `blocks.worktree_guard` | advanced | keep, off: refusing EnterWorktree in a session dispatch started; `GNOMONKIT_WORKTREE_GUARD=off` overrides; terminal only | keep |
| `blocks.retired_forward` | advanced | keep, off: a prompt typed into a retired primary is sent word for word to the project's current primary instead of being worked there; `GNOMONKIT_RETIRED_FORWARD=off` overrides; terminal only | keep |
| `work.approval_watch` | advanced | on, remind, off: when a prompt approves, defers or picks from a numbered decision, a one-line reminder to file or update its work item in that turn; `on` also checks once, before a turn that deferred something ends, that an item was filed or named; `GNOMONKIT_APPROVAL_WATCH` overrides it | on |
| `work.approval_phrases` | advanced | a list of your own approval phrases, matched case-insensitively at the start of a clause, on top of the built-in ones | none |
| `work.deferral_phrases` | advanced | a list of your own deferral phrases, matched the same way | none |
| `search.provider` | advanced | seltz, off: which provider answers the `web_search` tool ([WEB-SEARCH.md](WEB-SEARCH.md)); the `SEARCH_PROVIDER` plugin option overrides it | seltz |
| `search.key_source` | advanced | where `web_search` reads its provider key: `op://<vault>/<item>/<field>`, `env:<VARIABLE>` or `file:<path>`; empty, search is off ([WEB-SEARCH.md](WEB-SEARCH.md)); the core plugin's `search_key_source` option overrides it | not set |
| `search.order` | advanced | which web search sessions are told to use first: `builtin-first` (the built-in one; web_search is an optional second source) or `web-search-first` | builtin-first |
| `search.max_results` | advanced | results a `web_search` call returns when it names no number, at most 10 | 5 |
| `agent_jobs.folder` | advanced | the folder of job definitions `gnomonkit agent-jobs` runs as Claude Managed Agents sessions ([AGENT-JOBS.md](AGENT-JOBS.md)); `GNOMONKIT_AGENT_JOBS_DIR` overrides it | not set |
| `acknowledged.disclaimer` | recorded by setup | the disclaimer version you acknowledged | not set |

The interjector's session-dispatch also reads a `[dispatch]` table from this file: `auto_stop`
(true, false; default true), `stop_timeout_minutes` (a number above 0, at most 1440; default 15) and
`primary_client` (`"any"`, `"terminal"`, `"vscode"`; default `"any"`), `tab_seconds` (how long a VS Code
tab primary's own process is waited for after the link, 0 to 300; default 20), and `primary_model`,
`primary_effort`, `sub_model`, `sub_effort` (defaults `""`, `"medium"`, `"sonnet"`, `"medium"`),
`cleanup` (`"off"`, `"safe"`, `"ask"`; default `"safe"`), `cleanup_threshold` (how many SAFE leftovers it
takes before a session start says "N leftovers: run dispatch sweep", at most once a day; default 3) and
`worktrees_root` (a folder `sweep` also searches for worktrees; default the projects root). See
[session roles](../plugins/interjector/README.md#roles-one-primary-per-project-subs-that-stop-when-finished).
`profile set` manages `dispatch.primary_client`, `dispatch.primary_model`, `dispatch.cleanup` and `dispatch.paused_projects`; add the rest of the table by hand (`profile set` keeps
keys it doesn't know). A `GNOMONKIT_DISPATCH_*` variable of the same name wins over the file.

Which `primary_client` to pick depends on where you are when you reply:

| `primary_client` | On the desk | On the phone |
|---|---|---|
| `terminal` | its claude.ai/code link, or `claude attach <id>` in a terminal (in VS Code, the integrated terminal); not the VS Code session list (a second process on the conversation exits at once and loses your message) | always, while it runs |
| `vscode` | the VS Code tab | only while VS Code has the tab open and running |
| `any` | a tab where the `code` command is found, else as `terminal` | as the one it resolved to |

`gnomonkit setup remote on` sets `terminal` (pass `--client` for another), since remote work needs a
process that outlives the desk; `setup remote status` warns when `working.remote` is yes and the
client is `vscode`.

Session titles follow a `[naming]` table in the same way: `primary` (default `"{repo}:{task}"`), `sub`
(default `"sub:{parent}/{task}"`) and `prefix` (none by default). The fields, the rules a scheme must
keep and what happens when it breaks one are in
[session names](../plugins/interjector/README.md#the-orchestrator-off-by-default). Add the table by hand;
a `GNOMONKIT_NAMING_PRIMARY`, `_SUB` or `_PREFIX` variable wins over the file.

### Usage allocation

Each project's share of your weekly usage is not in this file: an agent can edit the profile, and raising
its own project's share would lift its own limit. It lives in `~/.gnomonkit/usage-allocation.toml`
(`GNOMONKIT_HOME` moves it), which only `gnomonkit usage` writes (from the board, a terminal, or the
orchestrator session on the owner's quoted order, either way; docs/OWNER-SWITCHES.md), and which the core
guard hook keeps agents from editing (a text check, not a sandbox: a script that writes the file directly is
stopped by nothing else). The orchestrator project for those orders is the owner's board pick, else the
one project the orchestration grants name: the profile can't name it, because an agent can write the profile.

| Key | Set with | Choices | Default |
|---|---|---|---|
| `budget.weekly` | `gnomonkit usage budget AMOUNT UNIT` | a number, per UTC ISO week; 0 limits nothing | not set: nothing is limited |
| `budget.unit` | `gnomonkit usage budget AMOUNT UNIT` | `usd` (API-equivalent dollars, priced as the effectiveness report prices them) or `tokens` (input, output, cache write and cache read) | `usd` |
| `[[project]]` `folder`, `share` | `gnomonkit usage allow FOLDER PERCENT` (`none` removes it) | an absolute folder and a percent of the budget; shares add up to 100 at most; the longest matching folder wins | none: a project with no share is not limited |
| `[[lift]]` `folder`, `week` | `gnomonkit usage lift FOLDER` | lets the project go past its share until the week ends | none |

From 80% of its share a project's sessions get a notice once each; at 100% new prompts there are
stopped until Monday 00:00 UTC or a lift. `gnomonkit usage` shows the budget, the shares and each
project's use this week. Use is counted from the transcripts, so it is an estimate of the plan's own
meter, not a reading of it.

An example `personal.toml`, as `profile set` writes it:

```toml
# Gnomonkit personal profile. See docs/PROFILES.md.
# Written by `gnomonkit profile set`, which checks every value. Comments are not kept;
# the previous version is saved beside this file as personal.toml.bak.

[communication]
decisions = "numbered"
reply_length = "short"

[working]
ask_before_acting = "risky"

[delivery]
ci = "hosted"
hosted_minutes_budget = 2000

[safety]
always_confirm = ["deleting data", "publishing anything"]

[acknowledged]
disclaimer = "1"
```

Machine (`~/.gnomonkit/machine.toml`, written by the first-session flow or by `profile set` with
`machine.shell=...` or `machine.kind=...`):

```toml
os = "windows"                # windows | macos | linux (detected)
shell = "powershell"          # the shell commands are written for (asked if several exist)
kind = "work"                 # personal | work | unknown (asked once; unknown counts as work)
gpu = "none"                  # detected; none if absent
label = "desk"                # optional, added by hand: the name work-item claims give this machine
```

`label` is never detected (a host name is not used in its place): without it, or the
`GNOMONKIT_MACHINE_LABEL` environment variable, a work-item claim says "an unlabelled machine".
