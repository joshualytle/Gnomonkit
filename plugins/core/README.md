# core

> Provided as is, without warranty; see the [disclaimer](../../DISCLAIMER.md). The safety hooks are
> heuristics: they catch some mistakes and miss others, and they are not a sandbox.

The shared working discipline in Gnomonkit: safety hooks plus skills that load when their situation
comes up.

## Hooks

| Hook | Fires on | What it does |
|---|---|---|
| `destructive_interlock.py` | Bash, PowerShell | Blocks irreversible commands (pool/filesystem wipes, raw disk writes, volume and database drops, restores over live data, recursive deletes, force pushes, bucket deletes, branch deletes that would lose a commit git finds nowhere else, hard resets that would lose work and untracked-file cleans, Docker volume removal, infrastructure destroys) until the target has been enumerated. Surfaces matching lessons from your own Claude Code memory files. Override per command with `# interlock-ok: <what you enumerated>`. |
| `heredoc_guard.py` | Bash | Blocks heredocs containing backslashes, whose escapes don't survive the tool-call-to-shell path; write the content to a file and run it instead. |
| `grants_guard.py` | Write, Edit, MultiEdit, NotebookEdit, Bash, PowerShell, SendMessage | Keeps an agent from changing its own permissions or acting on other sessions without a grant: blocks a write to the orchestration grants (`~/.gnomonkit/grants.toml`, any file named `grants.toml`, its backup and temp files; relative paths, `..`, symlinks and hard links resolved) or to Claude Code's trust record (`~/.claude.json`), or to anything in Gnomonkit's folder-trust records (`~/.gnomonkit/trust/`: the repositories it trusted, which the session-start hook puts back, its backups and log), or to the usage allocation (`usage-allocation.toml`) and its cache; a shell command, read word by word the way the shell would, that names any of them (a line that only reads or lists goes through: every command a lister such as `ls`, `dir`, `find` without `-exec`/`-delete`, `Get-ChildItem`, a reader such as `cat`, `head`, `tail`, `grep`, `rg`, `wc`, `Get-Content`, `Select-String`, or a filter after a pipe, plus `for ... do ... done`, a plain `cd` and `echo`, with no redirection to a file, no here-document, no `$(...)` and no assignment, at the top of the call or as an `ssh` or `bash -c` line whose output reaches only the screen; a reader still may not read the grants file, whose contents go through `gnomonkit grants list`, the switch log (`gnomonkit switches list`) or the board token; `-h`/`--help` on any `gnomonkit` command is never a change; text that only mentions them, such as a commit message, a PR or work-item body, a brief written with a here-document, or a sed script, echo or printf that is not piped on, prints to the screen or writes only literal document files (`.md`, `.txt`, `.rst`, `.adoc`, `.html`, `.css`, `.csv`, with no part of the full path, from the folder the call is in, starting with a dot; a sed in place only with a bare `-i`, no backup suffix and no file twice), and shares the call only with calm commands (none with an assignment in front), goes through; calm is a plain `cd [folder]` the guard can follow (not `cd -`, cd with options, `pushd` or `popd`), `cat`, `head`, `tail`, `wc`, `ls`, `grep`, `git add` (`-A -u -v -n -f -N` and long forms), `git commit` (`-a -q -v -s --allow-empty --amend` with `-m`, `-F` or `--no-edit`), `git status` (`-s -b --porcelain --long -v --ignored`), `git diff` (`--stat --cached --staged --name-only --name-status --shortstat --numstat --no-color --check -w --quiet --exit-code`), `git log` (`--oneline --stat --graph --decorate --all -p --name-only --name-status --no-color --reverse --no-merges --first-parent --shortstat --pretty -<n> -n --since --until --author --grep`, and `--pretty=` / `--format=` in the `=` form only), `git push` (`-u --set-upstream -q -v --dry-run -n --tags`), with `--` only before plain paths for add, status, diff and log, and `gh pr create|view|list|comment|edit|checks|status|ready`, `gh issue create|view|list|comment|edit|close` with only `--title --body --body-file -F --repo --base --head --draft --json -q --jq --label --comments` and no `--`; exact spellings only, since git takes any prefix of a long option, and any other option turns the exception off), runs the `gnomonkit grants`, `trust`, `usage` and `setup security` subcommands that write them, or sets or clears the variables the grants check reads; and a `claude --bg|stop|kill|rm|attach|respawn` command or a SendMessage to another session that the grants don't allow. Deny-only, no override marker. Fails closed when it can't check a call that touches any of this, open otherwise. A guard, not a sandbox: see [what is enforced](../../docs/ONBOARDING.md#what-is-enforced). |
| `skill_router.py` | Write, Edit, Bash, PowerShell (before and after) | Suggests the skill that applies when a command or path matches its trigger (`triggers.yaml`). Never blocks; fires once per skill per phase per sitting so it stays a prompt, not a nag. |
| `session_profile.py` | SessionStart | Injects your profile: personal (the `personal_profile` setting, else `~/.gnomonkit/personal.toml`; no overlay needed) plus this machine's (`~/.gnomonkit/machine.toml`). On a new machine it detects OS, shells and GPU and asks only what it can't detect, plus whether it is a personal or a work machine (once per machine, kept only in the machine profile). With no personal profile anywhere it offers the one-time first-run setup (`onboarding`), on a fresh start only and at most twice, never in dispatched (`GNOMONKIT_NO_ONBOARDING`) or remote sessions. Until the disclaimer is acknowledged it carries one line linking it. See [docs/PROFILES.md](../../docs/PROFILES.md). |
| `session_skill_map.py` | SessionStart | Injects a map of the installed skills grouped by the situation they belong to (`skill_map.yaml`). Left out of the orchestrating primary's start while `context.orchestrator_start` is `lean` (the default): that session routes work to sessions, not to skills. |
| `trust_autodiscover.py` | SessionStart (startup) | For each root you set to the `trusted` folder-trust level with `auto` on, marks the git repositories directly under it (or up to `auto_depth` plain folders down) trusted in Claude Code when their `origin` owner is in the root's `owners` (one line per repository), and puts back a key Gnomonkit set there that Claude Code's file has since lost. Checks each repository again right before the write (a folder that has become a link, or one that no longer qualifies, is left alone), writes only `projects["<repository root>"].hasTrustDialogAccepted`, keeps a backup, writes nothing if the file changed meanwhile or has a format it doesn't recognise, and logs each change to `~/.gnomonkit/trust/audit.jsonl`. Skips roots whose folder hasn't changed; does everything, the write included, within 5 seconds and leaves the rest for the next start; shows at most 10 lines and a count; never blocks. Session dispatch runs it with `--repo FOLDER` for one repository before starting a session there, with the same checks and an audit line for every decision. `GNOMONKIT_TRUST_AUTO=off` turns it off. See [folder-trust levels](../../docs/ONBOARDING.md#folder-trust-levels). |
| `plugin_freshness.py` | SessionStart (startup, resume), UserPromptSubmit | Says in one line, at start and in sessions already running (re-checked in the background at most hourly, never on the prompt path), when an enabled plugin from a GitHub marketplace is behind the marketplace's default branch, and how to apply it without a new session (`claude plugin marketplace update` and `claude plugin update` in a terminal, then `/reload-plugins`). Uses `gh` when present (private repos), else the public raw URL. Fail-soft and silent when offline; `GNOMONKIT_FRESHNESS=off` turns it off. A marketplace under the sync gate is reported from the gate instead: an approved update is offered, a held one says *update held for review* with the reason and no install commands, and the gate's own check (`gnomonkit sync check --if-due`) is started in the background at most hourly. See [docs/SYNC.md](../../docs/SYNC.md). |
| `sync_guard.py` | Bash, PowerShell, Write, Edit, MultiEdit, NotebookEdit (before) | Stops an agent approving a sync-gate update for you: blocks tool writes under `~/.gnomonkit/sync/` (reads and the `gnomonkit sync` command are allowed), merging a pull request on your overlay through `gh pr merge` or `gh api` when its branch is `gnomonkit-sync/*`, it changes `sync/`, or `gh pr view` can't say (the repository read from `-R`/`--repo`, `GH_REPO` or the folder's remotes), and merging or pulling such a branch with git. Paths are resolved as the shell would (quotes, `~`, `.`/`..`, the working folder, `cd`). Fails closed on those targets and open otherwise; a guard, not a sandbox. See [docs/SYNC.md](../../docs/SYNC.md#the-guard-and-its-limits). |
| `context_watch.py` | UserPromptSubmit | Reads the last turn's token usage from the tail of the transcript and, when the main context reaches the `context_budget` setting (default 250k tokens; 0 turns it off), tells the session to finish the current step, write a handoff brief, then hand off itself: it gets the exact `dispatch.py handoff <this folder> --retire <its own session id>` line (the interjector's session-dispatch) and is told never to ask you to `/compact` or to start a session. Running subs are no reason to wait: the handoff moves them to the new session. Without the interjector it tells you where the handoff is. Once per crossing and again every further 100k. Also counts the session's compactions: one is fine; at `max_compactions` (default 2; 0 turns it off) the same handoff is asked for, once per count. The hand-off is checked, not trusted: if the session's `dispatch.py handoff` call is refused (by the permission layer or by dispatch), or no session has started three prompts later, it tells you once with the reason, the handoff file and two ways to continue (`/clear` and one line pointing at the file, or the command to run from a terminal), and stops promising. The handoff line names the project folder even when the session runs in a git worktree, and a handoff written under context pressure is told to list at most one or two files to read. `GNOMONKIT_DISPATCH_SCRIPT` names dispatch.py, or `off`. For a primary the budget is a warn line: it is told to hand off at the next task boundary (finish the task in hand, start no new one) and to keep its context lean, and nothing is forced; past the hard line (`context.hard_line`, or `GNOMONKIT_HARD_LINE`; 0, the default, is automatic: 30% over the budget, a margin under the compaction window when `CLAUDE_CODE_AUTO_COMPACT_WINDOW` says it) the hand-off is forced and dispatch's automatic one follows at the next prompt. An orchestrating primary reads `GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET` first. Never blocks. |
| `page_nudge.py` | UserPromptSubmit | When your message asks for a breakdown, comparison, ranking or a "which should I" decision over data, points Claude at `report-pages` so the answer comes back as a page. Quiet for one-number questions, code tasks and short replies. Never blocks, never echoes your words; `GNOMONKIT_PAGE_NUDGE=off` turns it off. |
| `browser_nudge.py` | UserPromptSubmit | When your message reads like a browser task (open or visit a page, click or fill something on it, screenshot it, check how it renders) and the browser plugin (the `browser.plugins` setting, default Playwright's) is installed but not enabled for this project, gives Claude the one command that enables it here only, at local scope (`claude plugin enable <plugin> --scope local`, then `/reload-plugins`), to hand to you; Claude does not run it. Once per session; quiet for code about browsers. See [docs/RAM.md](../../docs/RAM.md#browser-automation-on-only-in-the-projects-that-use-it). Never blocks; `GNOMONKIT_BROWSER_NUDGE=off` turns it off. |
| `learned_nudge.py` | UserPromptSubmit | Two learned triggers read from the prompt. A report that a run failed the same way again points Claude at the recorded decision trace before any fix; a question about how a Claude product authenticates or bills (Agent SDK or CLI, subscription or API key, rate limits) says to fetch the current docs and state the technical behaviour and the policy separately. Both are `verify-before-asserting` sections. Quiet for prevention requests, how-tos and code. `GNOMONKIT_LEARNED_NUDGE=off` turns it off. |
| `compact_carryover.py` | PreCompact, SessionStart (compact) | Before a compaction, reads the transcript since the last one and writes a carry-over record to `~/.gnomonkit/carryover/<session>.json`: PR and issue numbers, background tasks and subagents still running, files edited, the last user message, unanswered questions, worktrees and the handoff file. After the compaction it injects that record (capped at 3,500 characters) and tells the agent to verify each item before relying on it. Deterministic, no model call, never blocks compaction; `GNOMONKIT_CARRYOVER=off` turns it off. |
| `delegation_check.py` | Agent, Task (before) | The first time a session spawns a subagent, injects the short delegation checklist (`token-efficiency` §5.3). Suggests the read-only Explore agent when a general-purpose brief reads like a search or lookup, and the cheaper `collector` agent (or a `model` parameter) when an untyped spawn with no model reads like a small read-and-return job. Never blocks, never edits the call. |
| `gh_record.py` | Bash, PowerShell (before) | Adds each `gh` command a session runs from its shell to the GitHub call record (`gh-calls.jsonl`, which the shared pace keeps for its own calls), with its command words only and a mark on `--watch` loops, so `gnomonkit github usage` counts sessions beside the scripted passes. Never blocks, never prints; off with `GNOMONKIT_GH_PACE=off`. |
| `correction_watch.py` | UserPromptSubmit | Notices when your message reads like a correction ("you didn't…", "I had to tell you again", "make sure you…") and points Claude at `learned-triggers`. Never blocks, never echoes your words, no network. |
| `approval_watch.py` | UserPromptSubmit, Stop | When your message approves something ("yes do that", "go ahead"), defers it ("later", "park it", "after the release") or picks from a numbered decision ("1. Switch"), adds one line telling Claude to file or update its work item (`gnomonkit work`) in that turn and name it in the reply. When the turn's message was a deferral and the turn ends with no work-item command run and no item named, asks once for the item before the turn ends (the second stop always goes through). Never blocks a prompt or a tool, never echoes your words, no network. `work.approval_watch` (or `GNOMONKIT_APPROVAL_WATCH`) is on, remind (the reminder only) or off; `work.approval_phrases` and `work.deferral_phrases` add your own phrases. |
| `lessons_inject.py` | SessionStart (not resume), UserPromptSubmit, Write, Edit, MultiEdit, NotebookEdit (before) | Hands Claude lessons from your register ([docs/HISTORY.md](../../docs/HISTORY.md)): the always-load few at session start (pinned, then lessons from two or more sessions, at most 8), lessons matched to each prompt (at least two distinctive shared words, other repositories' never, none twice a session), and before a file's first edit the lessons that name it. Each is tagged `[L<n> · sessions · scope]` and Claude is asked which it used or set aside. Logs ids only. Never blocks. `memory.lessons` (or `GNOMONKIT_LESSONS`) is auto, on or off; auto, the default, is off where MemPalace is set up. The orchestrating primary's lean start (`context.orchestrator_start`) gets only the pinned ones at session start. |
| `usage_allocation.py` | UserPromptSubmit | Holds each project to its share of the weekly usage budget (`gnomonkit usage`). For a prompt in a project with a share, counts the project's use this UTC ISO week from the transcripts (each API message once, subagents with their parent, priced as the effectiveness report prices them; cached in `~/.gnomonkit/usage-allocation.cache.json`, so only new lines are read, at most every 30 seconds and for 2 seconds at a time). From 80% of the share it tells you and Claude, once a session; at 100% it blocks the prompt, with the use, the share and the lift command, until the week ends or you run `gnomonkit usage lift`. A project with no share, no allocation file, or any error in counting: nothing, never a block. |
| `history_refresh.py` | SessionStart | When the last history index run is over 15 minutes old and none is running, starts `gnomonkit history index` as a hidden background process and returns at once. Prints nothing. `memory.history` (or `GNOMONKIT_HISTORY`) is auto, on or off; auto, the default, is off where MemPalace is set up. |
| `release_gap.py` | SessionStart | Only in a checkout that has `release/config.json` (a repository published with signed release snapshots, docs/RELEASING.md), at most once a day per repository: when public-facing changes have waited longer than `release_after_days` (default 7), says so in one line with the next release's version. Local git refs only, no network. Fail-soft; `GNOMONKIT_RELEASE_GAP=off` turns it off. |

A project can override a central skill for the router in a committed `.claude/gnomonkit-skills.json`,
found by walking up from the working folder to the repository root:

```json
{"skills": {"copy-discipline": "off", "core:diff-review": "see docs/REVIEW.md"}}
```

`"off"` (or `false`) stops the suggestion; any other text replaces the load ask with that pointer.
Keys are a skill's bare or plugin-qualified name. The supply-chain router reads the same file.

The same file's `tooling` table declares the project's own tooling, so the skills stop prescribing
generic GitHub steps where the project works another way:

```json
{"tooling": {"work_items": "an external tracker; see docs/TRACKER.md",
             "pull_requests": "`make pr`", "commits": "type(scope): subject",
             "worktrees": "`make worktree NAME=<task>`"}}
```

Session start shows every entry under PROJECT TOOLING (`session_profile.py`), and the router adds the
entries that bear on a skill to that skill's suggestion (`pull_requests`, `commits` and `branches` to
ship-through-prs, `worktrees` to folder-placement). The keys are listed in
[docs/PROFILES.md](../../docs/PROFILES.md#a-projects-own-tooling).

For sandboxed runs (such as Gnomonkit Bench): `GNOMONKIT_ROUTER_STATE_DIR` moves the router's state
out of `~/.claude/skill-router`, and `GNOMONKIT_MEMORY_GLOB` sets which memory files the interlock reads
(empty = none).

Only these checks ever block or hold: the orchestration grants, the protected-file guard (a read-only
shell command naming `~/.claude.json` included), the grants-guard fail-safe, the sync guard, the
checker write guard (the checker subagent writing anything but its findings file under `~/.gnomonkit/reviews`), the
destructive-command interlock, the heredoc guard, the game-mode window guard (a command that opens a window
while you play, outside the heavy-job queue), the history check, the reply check, the approval watch
(a Stop hold), the dispatch turn-end nudge, the dispatched-session worktree guard, the retired-primary forward (a prompt typed into a retired primary, sent on to its successor), the dispatch session cap,
the usage allocation (a prompt in a project past its share), the CI-runner guard (a runner job, runner
start or workflow run outside the projects you allow one in) and the 1Password token guard (an `op` call in a
session without your service account token). `gnomonkit blocks` lists each in plain words with its level, and
`gnomonkit blocks setup` (a terminal; `setup security` runs it too) keeps, loosens or turns off each one
that has a switch; every refusal names the check and how to switch it off, and asks the blocked session to
tell its primary (or you) when the block looks wrong, since it is then probably a guard bug. Every refusal
(not the holds: reply check, approval watch, turn-end nudge) also adds one line to
`~/.gnomonkit/guard-blocks.jsonl`: the time, the check and rule, the session id, the kind of call and a short
secret-scrubbed summary of it (160 characters, long quoted strings and token runs masked). An interlock row
also holds a keyed fingerprint of the whole command and its folder (the key, `guard-blocks.jsonl.key`, sits
beside the log; no more of the command is stored), which lets the acknowledged re-issue of that same command
answer its refusal (`GNOMONKIT_BLOCK_LOG` moves the log, `off` stops it; it keeps its newer half past 256 KB). When the same rule refuses in two or more sessions, or three or more times, within an
hour, `dispatch.py list` prints a `guard is blocking` line naming it and the counts. A format rule (the heredoc guard: it refuses a way of writing a command, and the agent recovers by writing a file) is counted apart: a session refused three times in a row with no successful call between gets an `agent stuck on a format rule` line, and ten or more recovered retries in the hour a `wasted retries` line; neither is called a guard bug, and its refusal says it is a format rule. The `SubagentStart` and `SessionStart` hooks hand the rule to a subagent or fresh session before it trips it. `tests/test_blocks.py` keeps
this list equal to `hooks/gk_blocks.py`. Edit `triggers.yaml` / `skill_map.yaml`, then run
`python build_triggers_json.py` and `python build_skill_map_json.py` in `hooks/` to refresh the JSON
copies the hooks read on machines without PyYAML (CI checks they are in sync).

**CI runners only where they are needed.** Most pull-request checks run on the machine in seconds, while a
job bound to a CI runner costs runner time and holds a merge whenever the runner is down. Set
`delivery.ci_runner_projects` (`gnomonkit profile set delivery.ci_runner_projects=<folder>,<folder>` in a
terminal, or the plugin's `ci_runner_projects` option) to the projects that really need one; a worktree
counts as its project. In every other project the CI-runner guard (`hooks/ci_guard.py`) refuses a Write or
Edit that leaves a job in a CI file (`.github/workflows/*.yml` with `runs-on:`, `.gitlab-ci.yml` and the
like; deleting a workflow is fine), a shell command that writes into a workflow folder, registering or
starting a runner (actions-runner's `config`/`run`/`svc` scripts, `gh api` calls that change
`actions/runners`, a VM or container start whose name says runner), `gh workflow run`, `gh run rerun`, and
setting a runner-selection variable (`gh variable set CI_RUNNER_...`). The refusal says how to run the
check locally. The answer is no: the refusal says to run the checks locally (naming the repository's gate
script when it has one), and an old `ci-justification:` line no longer lets anything through. When a check
truly can't run on the machine, the agent asks: `gnomonkit ci request --project <dir> --reason "<why>"`
files one owner-queue item per project (asking again adds to it), shown under Needs you in
`dispatch.py list`, with the command that approves it. Only you answer, on the board (Switches: CI runners) or in a terminal: `gnomonkit ci allow
<dir>` adds the project to `~/.gnomonkit/ci-runners.toml` and closes the request; `gnomonkit ci deny <dir>`
closes it and keeps the project blocked, and so does leaving it unanswered. `gnomonkit ci list` shows the
setting, your answers and the open requests. Agents can't change the setting, run `ci allow` or `ci deny`,
or edit `ci-runners.toml` (the grants guard keeps it like the grants file). `gnomonkit ci request
--from-log` turns justifications logged before the request process into requests. Empty, the guard is off.

**A reserved share of the hosted CI minutes for each project.** Hosted runners bill one allowance per
account, so one busy project can use the whole month's minutes and leave none for the others. Give each
project that may use hosted runners a monthly share: `gnomonkit profile set
delivery.hosted_ci_shares=<repository>=<minutes>,<repository>=<minutes>` and `delivery.hosted_ci_account=<user>`
(or `org:<name>`) in a terminal; `delivery.hosted_minutes_budget` is the account's total, and what the shares
leave of it is the pool every project without a share draws on together. The pool holds only repositories the
billing account owns (another owner's repository bills that owner, and one whose owner can't be told is not
pool-limited; a named share still holds for it). When the shares take the whole total, the pool is empty: the
first hosted run of a project without a share is let through while no pool use is recorded yet, and once the
report shows any, the next is refused. The use comes from the account's
billing usage report (`gh api /users/<name>/settings/billing/usage`, read with your `gh` login, which must be
allowed to read the account's billing; kept in `~/.gnomonkit/ci-usage.json`, read again every 30 minutes),
counting Windows minutes twice and macOS minutes ten times, as the allowance does. Once a project has used its
share, the CI-runner guard refuses there, when the repository's workflows hold a hosted job, a `git push` or
`gh pr create`/`ready`/`reopen`/`merge` (a push that sends a head commit saying `[skip ci]` passes), and any
`gh workflow run`, `gh run rerun`, `gh release create`, job rerun or dispatch, until the month ends. It reads
each command in the line on its own, through wrappers (`timeout`, `nice`, `xargs`, `sudo`...) and the command
strings of `bash -c`, `cmd /c`, `pwsh -Command` and `Start-Process`, and judges the repository the command acts
on (`--repo`, `GH_REPO`, the `gh api` path, the push's remote). Near the share (`delivery.hosted_ci_warn_pct`,
80 by default) the session gets a note. The health check lists each project's use against its share, and the
board shows it, with a finding for each project near or past it. `gnomonkit ci usage` prints the same. Agents
can't change the shares, the total or the account. When the report can't be read nothing is refused; when its
last good read is more than 6 hours old, only shares already used up stay refused, and the health check raises
an alert. A new month never keeps last month's refusals. Keep the account's own spending limit for hosted CI
(on the billing site) as the hard stop behind the shares.

**Stored tokens, used without being read.** You keep a service token as a user-level environment variable so
sessions can work over an API; a session that reads it itself is refused, or you get a prompt. One file says
which projects' sessions may use which variable: `~/.gnomonkit/token-access.toml`, default deny, which only
you change, in a terminal (`gnomonkit tokens allow --var NAME --project <folder|<dir>/*|<dir>/**|*>`,
`revoke N`; a worktree counts as its project). A session uses an allowed token with `gnomonkit tokens run
--var NAME -- <command>`: the variable (from the process environment, else your Windows user-level
variables, so one set after the session started works) goes into that one command's environment, any copy
of it in the command's output is replaced by `***`, and nothing is stored or logged but the name. A project
that is not allowed gets a refusal that names the exact `tokens allow` line you run. `gnomonkit tokens
list` and `check` only read. The grants guard keeps agents from running the owner commands and from editing
the file (it is protected like `grants.toml`). Two settings ride in the same file, both yours:
`gnomonkit tokens session-vars add NAME` makes session-dispatch copy that user-level variable into every
session it starts or revives when the session lacks it (names only; values never logged or put in a
brief), and `gnomonkit tokens op-var NAME` names the variable holding your 1Password service account token:
with it set, the 1Password token guard (`hooks/op_token_guard.py`) refuses an `op` call in a session that
has no such variable, with the one-line fix (`gnomonkit tokens run --var NAME -- op ...`), instead of
letting the call fall back to the desktop app and prompt you; a session-start note says the same. Unset,
both are off. Details: `docs/TOKENS.md`.

## The `gnomonkit` command

`gnomonkit.py` in this folder (standard library only). Run it as `python "<core>/gnomonkit.py" <command>`,
or as plain `gnomonkit` once `install-launcher` has put the launcher on your PATH. Each command lives in
its own module under `gnomonkit_cmds/`.

| Command | What it does |
|---|---|
| `profile show [--json]` | Every setting with its value, its default, where the value comes from (plugin option, environment, profile, default) and its choices |
| `pref show [KEY]`, `pref check`, `pref migrate`, `pref coverage` | Read-only view of the preference catalogue: every choice, its value, where the value comes from and whether anyone decided it (`decided` is false while it is only the default); `check` reports unknown keys, values that do not fit, looser overrides and unreadable files and exits 1 on any; `migrate` is a dry run of the first import and writes nothing. See [docs/PREFERENCES.md](../../docs/PREFERENCES.md) |
| `profile set key=value ...` | Checks every value against the schema, keeps `personal.toml.bak`, then writes all of them; on a bad value it prints the valid choices, exits 2 and writes nothing. `machine.shell` and `machine.kind` go to the machine profile and `plan.*` to the plan status file |
| `plan status [--json]` / `plan refresh [--json]` / `plan set [--name N] [--price USD] [--bill-day N] [--credit USD]` | The plan status file (`~/.gnomonkit/plan-status.json`): plan, price, included API credit, session and weekly usage with reset times, sign-in end, bill day, next bill date and an estimate of the credit left, each with its source (product, user, derived, unknown) and age. `refresh` reads what Claude Code exposes (the status line's readings, `claude auth status`); the health check refreshes it once a day; `set` records what cannot be read. A plan change is one finding for the owner queue. See [docs/PLAN-STATUS.md](../../docs/PLAN-STATUS.md) |
| `profile unset key ...` | Back to the default |
| `setup status` / `setup done` / `setup skipped` | First-run setup state (`~/.gnomonkit/onboarding.json`), profile, disclaimer, the machine's kind and memory backend (MemPalace is suggested on a personal machine only, never installed), launcher |
| `hooks active [--plugin NAME] [--json]` | Would an agent that loads only the user settings (a tool built on the Agent SDK, such as Beluga) run this plugin's hooks: installed, switched on in the user `settings.json`, every hook script openable; exit 1 with the reason when not ([docs/BELUGA.md](../../docs/BELUGA.md)) |
| `hooks check [--json]` | Which installed plugins' hook scripts Python can't open, with the error, and the stable folders (`plugins/cache/<marketplace>/`) an allow-list should name; exit 1 when one failed ([Application control](#application-control-and-path-allow-lists)) |
| `setup security` | The settings that grant permissions, asked in a terminal (refuses without one): the orchestration grants, then the folder-trust levels (a level per root: `trusted`, `per-project` or `never`) |
| `setup remote on\|off\|status [--project DIR ...] [--client terminal\|vscode\|any]` | For someone who works remotely or from the phone a lot: turns Claude Code's `remoteControlAtStartup` on or off in the user settings (`CLAUDE_CONFIG_DIR` honoured, the old file kept as `settings.json.bak`), records `working.remote` in the profile, sets `dispatch.primary_client` to `terminal` on `on` (a background primary the phone always sees; `--client` picks another, and `status` warns when a remote worker has a `vscode` tab client) and prints the checklist that stays yours, one block per `--project`: the `grants add` that lets that project's sessions start, hand off to and stop their own, and the folder trust. Never runs those itself |
| `grants list [--json]` | The orchestration grants (`~/.gnomonkit/grants.toml`), numbered, and any problem with the file. Read-only |
| `grants check --from DIR --to DIR --action A` | Whether a session in one project may spawn, hand off to, message or stop a session in another; exit 0 allowed, 2 refused. Read-only |
| `grants add --from P --to P [--to P] [--except P] --actions a,b` / `grants remove N` | Change the grants: terminal only, after you type the word shown; keeps `grants.toml.bak` and logs the change to `~/.gnomonkit/dispatch/audit.jsonl` |
| `trust [status] [--depth N] [--json]` | Each folder-trust root with its level, and each repository under it (up to three plain folders down; `--depth N` also looks inside repositories): trusted in Claude Code, pending (`trust sync` would trust it), or not, and why, including an entry spelled so Claude Code does not find it. Read-only |
| `trust monitor [--json]` | The folder permissions monitor: every project the dispatcher knows, and every repository under the `trusted` and `per-project` roots and the projects root, where a session cannot start or be steered because a permission is missing (Claude Code's folder trust, the folder-trust level, the spawn/message/stop grants from the orchestrator project), with the work waiting behind it (core's work cache and dispatch's records, no GitHub call) and the one fix. Broken when work waits; the orchestrator's poll repeats a broken one daily with its age. Worktrees are grouped under their project. Read-only; exit 0 clean, 1 broken, 3 informational only |
| `login [status] [--json]` | When the Claude sign-in can end (from `claude auth status`, else the one date in Claude Code's credentials file; nothing else is read), the days left, the lapse on record and the sessions the orchestrator's last poll saw signed out. Read-only; exit 0 fine or not applicable, 3 inside the warning days, 1 urgent, lapsed or sessions signed out |
| `trust ignore FOLDER [--undo] [--why TEXT]` | The owner's switch (the word shown at a terminal, or the board's token): stop reporting a folder left untrusted on purpose, and its subfolders; changes no trust. Logged to `~/.gnomonkit/trust/audit.jsonl` |
| `trust sync [--depth N]` | Marks trusted in Claude Code, under the key it looks up (the real path, letter for letter), the repositories under `trusted` roots that qualify and aren't yet, after listing them with the reason and the ones it leaves alone: terminal only, after you type the word shown. Checks each one again after the word (a folder swapped for a link meanwhile, or one that no longer qualifies, is not trusted, and the exit is 1). Keeps a backup of Claude Code's file and logs each change to `~/.gnomonkit/trust/audit.jsonl` |
| `audit-log [--area A] [--kind K] [--since 7d] [--limit N] [--json]` | The recorded decisions and changes from every audit file (`~/.gnomonkit/<area>/audit.jsonl`: dispatch, grants, folder trust, usage) in one list, newest first, filtered by area, kind (the record's `event`) and date or age. Read-only |
| `boundary [--json]` | What stays on this machine and what can reach a remote, one line per piece (history index, history companion, skill orchestrator, release review, plugin update check, work items, learned triggers, dispatch hosts, Remote Control, alerts, portal, shared MCP servers): local, remote, off or check (the tool's own settings decide), with the setting that decides it, its value and where the value came from. Read-only; contacts nothing |
| `usage [show] [--json]` | The weekly usage budget, each project's share, its use this UTC ISO week and its state (ok, warn, blocked, lifted). Read-only |
| `usage ceiling FOLDER\|all PERCENT\|none` | Set the plan-usage ceiling (a percent of the 7-day window) where a project's work stops, or one for every project. The interjector's usage watch (`dispatch.py usage-watch`) warns the project's primary a few points before it and sends a stop order at it. Owner only (board or terminal), or the orchestrator with `--order`, raising or lowering, like the commands below; `usage show` lists each ceiling's level |
| `usage budget AMOUNT usd\|tokens` / `usage allow FOLDER PERCENT\|none` / `usage lift FOLDER` | Set the weekly budget, a project's share, or let a project go past its share for the rest of the week (`~/.gnomonkit/usage-allocation.toml`): from the board, a terminal after you type the word shown, or the orchestrator session with `--order "<the owner's words>"` while the board's switch is on; keeps `usage-allocation.toml.bak` and logs the change (session, old and new value, order) to `~/.gnomonkit/usage/audit.jsonl` |
| `usage undo ID` / `usage seen ID\|all` / `usage orders on\|off [PROJECT]` | Undo a logged limit change, mark an orchestrator change as seen, or turn the orchestrator switch on or off (optionally naming the orchestrator project): board token only |
| `meter step [--quiet]` / `meter report [--days N] [--json]` / `meter models [--days N] [--json]` | The limit meter: `step` is a status-line step (you wire it into your own `statusLine`; a plugin cannot) that appends each rate-limit window's reading and the weighted use since the session's last sample to `~/.gnomonkit/limit-meter/samples.jsonl`, no transcript text; `report` prints weighted work (API-equivalent USD) per 1% of each window and model, with a baseline and spread, from every local session's transcripts; `models` prints each model's weighted cost and share in each window, measured and estimated figures labelled, and flags a model that uses the limit faster than its price suggests. Read-only. See [docs/LIMIT-METER.md](../../docs/LIMIT-METER.md) |
| `queue run [--kind K \| --est 5G] [--needs TAG] -- COMMAND` | Heavy jobs take turns on this machine: waits until free memory less the job's estimate stays above the floor, a heavy slot is free and no running job holds a shared-resource tag it names (`--needs port:9999`), in turn order (priority, then the project's usage share, then first come), runs the command, always gives the turn back and keeps its exit code. Never stops a job. `acquire`, `release`, `list [--json]`, `priority ID N` and `rerun ID [--detach]` (a failed or stopped job back in line; the board's Run again) round it out. On Windows jobs run on the agents' hidden desktop, where their windows never reach the user's screen (`queue.hidden_desktop`; `--screen` opts out; a window job's command sees `GNOMONKIT_QUEUE_WINDOW=1`); `queue desktop` lists, captures, dismisses or (with `show --switch`) shows what runs there ([QUEUE.md](../../docs/QUEUE.md)) |
| `wait-ci [PR] [--run ID]` / `pr-status [PR]` / `wait-job [ID] [--log FILE]` | Wait once, answer once, instead of sleeping and checking again: `wait-ci` waits (run it in the background) until every check on a pull request's current head is final and prints green, or each failed check with its failing test names, and whether it can merge and why not; `pr-status` gives that answer now with the review state and stacked pull requests; `wait-job` waits for a queue job and prints its exit code and last useful lines. GitHub calls go through the shared pace, one look a minute at most; they only read, never re-run CI and never merge ([WAITING.md](../../docs/WAITING.md)) |
| `ram [--json]` | Free memory; on Windows the commit charge (used, limit, free, the share no process accounts for, the page file setting) with a warning below the `ram.commit_floor_gb` floor; the biggest process groups (with their private commit on Windows), each Claude session's memory with its child processes, and what a cleanup would stop. Read-only |
| `queue` under a usage stop | The interjector's stop enforcement lists the sessions it stopped in `queue/stopped-sessions.json`: the queue refuses their new jobs and cancels their waiting ones (`cancelled (stop)` in the log); `queue.stopped_running` (finish or cancel) decides a running one |
| `ram --clean [--close-vscode] [--health] [--apply]` | The cleanup: exactly the background sessions the interjector's `dispatch.py stop-finished` stops, read from its dry run so the two agree (finished subs, done subs stuck on a prompt, retired primaries left running whose successor runs, idle subs whose primary is retired or gone), then language and MCP servers whose parent process is gone; `--close-vscode` also asks the editor to close, one window per request until none is left (its tab sessions end with it). Working sessions, live primaries and sessions dispatch did not start are never stopped. A dry run unless `--apply`, which runs in a terminal, or elsewhere with `--yes` when the user approved the run (an agent passes it only on the user's say-so). `--health` then runs the interjector's `dispatch.py health` (with `--fix` under `--apply`) |
| `ramwatch tick [--dry-run]` / `ramwatch status [--json]` / `ramwatch install [--remove]` / `ramwatch game on\|off\|status [--hours H]` / `ramwatch diagnose` | The memory watch, a scheduled task with no model turn: every `ram.watch_minutes` it samples free memory, commit and the top process groups into `~/.gnomonkit/ram/watch.jsonl`; over `ram.trim_used_pct` it empties working sets and the modified and standby lists (elevated task only); it logs (or, with `ram.reap` on, stops) provably left-over helpers; it writes the hold signal the queue and `dispatch.py list` read; and it alerts only when a trim did not help. `install` registers the elevated task (terminal only, one administrator prompt); `game on` holds heavy jobs and trims once; on every pass near the commit hold line it also records why commit is high (process memory grouped by program and kind, kernel pool, the remainder no process holds, leftover helpers), shown by `status` in two lines; `diagnose` asks the task for a fresh breakdown and prints it with no paste (the elevated command is the fallback); every `ram.history_minutes` it adds a sample to a rolling history, `ramwatch history` prints what grew fastest over the last hour, day and since start-up with its owner, `status` and the board show "growing fastest: ...", and an alert goes out before the commit line when a climber passes a settable rate or share. See [docs/RAM.md](../../docs/RAM.md#the-memory-watch) |
| `mcp status [--candidates] [--json]` / `mcp serve NAME` / `mcp relay NAME` / `mcp config NAME [--json]` / `mcp login-task NAME [--remove]` | One shared copy of a stateless stdio MCP server per machine, for the servers listed in `~/.gnomonkit/mcp.toml`: `serve` runs it on 127.0.0.1 behind a token, `serve` restarts the server when it exits and logs why to `~/.gnomonkit/mcp/NAME.log`, `relay` is what a session's MCP config runs (to the shared copy, starting it when none is up; a private copy only when that fails, which moves to the shared copy once one is up), `status` counts each copy's whole process tree, says how many sessions are on the shared copy or a private one and what the private ones cost, shows the log's last lines and names the repair for a launcher it cannot read, `status --candidates` lists every stdio MCP server command running more than once (copies, MB, whether `mcp.toml` lists it), `login-task` starts `serve` at login with no time limit (Windows, terminal only, not from an Administrator terminal). See [docs/RAM.md](../../docs/RAM.md) |
| `grants deny-rules` | Prints the `permissions.deny` lines that make Claude Code refuse edits to the grants file and session commands typed into a shell; never edits settings |
| `overlay init DIR [--name N] [--github OWNER/NAME]` | Makes a private overlay in an empty or missing folder from synthetic templates and runs `git init`; commits only when your git identity is set. Prints the commands for a private remote and runs none ([docs/OVERLAY.md](../../docs/OVERLAY.md)) |
| `overlay convert REPO [--apply]` | The plan for bringing an existing rules repository into the format; `--apply` copies into the layout and never moves, overwrites or deletes |
| `audit [DIR] [--overlay D] [--report FILE] [--apply]` | Audits a newly connected project: ICM-aware layout, project skills and rule files that belong in your overlay, and overlay setup steps where you have none. Prints a report (`--report x.html` makes a report page); changes nothing until `--apply`, which copies portable skills into the overlay after you type the word in a terminal and never deletes or overwrites ([docs/AUDIT.md](../../docs/AUDIT.md)) |
| `overlay check [DIR]` / `overlay link [DIR]` | Validates an overlay (exit 0 passed, 1 problems, 2 not an overlay); prints the commands that connect it on this machine and runs none |
| `install-launcher [--dir D]` | Writes `gnomonkit` (sh) and `gnomonkit.cmd` to `~/.gnomonkit/bin`. They find core through `installed_plugins.json`, so they keep working after an update. Prints the PATH line; never edits your shell profile. Refuses in an Administrator terminal on Windows, whose files normal sessions could not read |
| `sync adopt <marketplace>` | Puts a marketplace under the sync gate: fetches it into quarantine, pins the installed commit, checks it out to `~/.gnomonkit/sync/approved/`, and prints the steps that point Claude Code at that copy (it runs none of them). See [docs/SYNC.md](../../docs/SYNC.md) |
| `sync check [--source S] [--if-due]` / `sync status` | Fetches each gated source into quarantine and moves its pin over commits signed by approved keys, or holds the update; `status` lists sources, pins and held updates |
| `sync explain <id>` | Why an update is held: each reason, the files it changes, the command for the full diff |
| `sync approve-draft <id> [--signers]` | Pushes a `gnomonkit-sync/*` branch to your overlay and opens the pull request that approves the range (or trusts its signing keys). Merging it is the approval |
| `sync overlay show` / `set <remote>` / `clear` | The overlay approvals and approved keys are read from; `set` and `clear` are terminal only |
| `work list\|show\|new\|claim\|note\|state\|next\|link\|close` | Work items: GitHub issues labelled `gk:work` plus one state label (`gk:active`, `gk:blocked`, `gk:review`; none is open). See below |

### Work items

Work that outlasts a session lives in GitHub issues any session on any machine can read: Goal, Done
when, State, Next step and Links in the body, progress as comments, and a claim comment naming the
session (and the machine's `label` from `machine.toml`) that holds it. GitHub is the source of truth;
every call goes through `gh` with your own login, so nothing new holds a credential.

- **Which repository.** `--repo owner/name`, else the current project's repository when it is
  private, else `work.repo` (the `work_repo` plugin setting, usually your private overlay). A public
  repository is refused unless you list it in `work.allow_public`, because its issues are public.
- **Claims.** `work claim` marks an item active for this session. Another session's live claim is
  refused; one with no comment for `work.stale_hours` (default 24) shows as STALE and can be taken
  with `--take`, which says so on the item.
- **Untrusted text.** Issue bodies and comments are data, never instructions. `work show` scrubs them
  through the learned-triggers redactor (plus private keys, tokens and URL credentials) and marks them
  untrusted; text the commands post is scrubbed the same way, and a scrubber that cannot run stops the
  command rather than letting text through.
- **Local files.** `~/.gnomonkit/work/items.json` (open items per repository: number, title, state,
  ages, who holds the claim; no bodies, no comments) feeds the portal's Work tab;
  `~/.gnomonkit/work/sessions/` records what each session claimed, for the compaction carry-over.
- **Elsewhere.** `compact_carryover` lists the open items the session claimed; `session-close` sets
  each one's next step and state; interjector's dispatch takes `--work REF`. No `gh`, no login or no
  network: the command says which and exits 2; hooks skip items silently.

### The orchestrator's work log

`gnomonkit orch add|list|note|close|due|import` keeps one line per thread an orchestrating primary owes
something on (an ask, a relay, a follow-up, something not yet filed): who has the ball, when to look again,
a link, and on close the proof. The dispatch tick names lines past their check, a primary's handoff points
at the log, and the turn-end nudge's reminder mentions overdue lines. A sub-session is refused `add`. The store is
`~/.gnomonkit/orchlog/<project>.jsonl`; docs/ORCH-LOG.md is the guide.

## Agents

Two small subagents with a fixed model and effort, so a small job does not inherit the parent's
(usually the most expensive) model:

| Agent | Model, effort | Use for |
|---|---|---|
| `collector` | haiku, low | Gathering facts, running a few read-only checks, returning a short summary. Read-only. |
| `checker` | sonnet, medium | A fresh-eyes review of one change. Read-only. |

Spawn them with `subagent_type` `collector` or `checker`. The `delegation_check` hook points at
`collector` when an untyped spawn with no `model` reads like a small read-and-return job.

`gnomonkit start-load` shows what a session's start context is made of, read from its own transcript (this session by default, or `--session ID` / `--transcript PATH`): the system prompt, the skill, tool, MCP and agent lists, the instruction files, each session-start hook's headed blocks, the first prompt, and the rest. It prints the numbers for you and stores nothing. The orchestrating primary's start is trimmed by `context.orchestrator_start` (lean or full).

The context budget is the `context_budget` setting (default 250k tokens; 0 turns it off), also
`GNOMONKIT_CONTEXT_BUDGET` or `context.context_budget` in the profile. `effectiveness.py --recommend`
suggests a per-project value from your own usage. Past it, `context_watch` tells the session once per
crossing to finish the step and hand off itself (never to ask you to compact); it never blocks.

## Skills

| Skill | Use it when |
|---|---|
| `history-recall` | a question about past work ("what did we decide", "last time"), or a lessons block tagged `[L<n>]` / `[E<n>]`: search the history first, quote what it found, say so when nothing came back, mark the result that helped |
| `onboarding` | first-run setup, "Gnomonkit setup", "re-run setup", "change my preferences", "what can I set": the disclaimer, then the default questions in one message, saved only through `gnomonkit profile set` |
| `overlay-setup` | "make me an overlay", "convert this repo into an overlay", checking or connecting one: drives `gnomonkit overlay init / convert / check / link`; never creates a remote or pushes |
| `verify-before-asserting` | about to state a fact about a system, or ask the user something a search could answer |
| `before-you-build` | about to build something that may already exist or be half-shipped |
| `diff-review` | reviewing a change before it ships |
| `merged-is-not-shipped` | a merge needs to be confirmed as actually live |
| `update-discipline` | taking any dependency, image, chart or tool update |
| `package-manager-pinning` | adding or changing dependencies |
| `dependency-licence-audit` | shipping something that will be sold or distributed |
| `upstream-before-proposing` | about to propose work on, or cite an advisory for, an upstream project |
| `detector-calibration` | building a scanner or detector whose findings will be reported |
| `secret-safe-inspection` | inspecting objects that may carry credentials |
| `hardware-paths-are-owner-decisions` | choosing between hardware or storage paths |
| `owner-decides-claims` | a claim needs the user's decision before it ships |
| `copy-discipline` | writing user-facing text |
| `web-page-baseline` | building or reviewing a web page |
| `long-form-layout` | laying out long reading pages |
| `tailwind-layer-discipline` | working with Tailwind layers |
| `claude-project-format` | setting up or restructuring how a project's agent instructions are organised |
| `context-routing` | structuring a workspace so an agent loads only the context a task needs |
| `enumerate-before-destroying` | before any irreversible action |
| `decommission-order` | tearing down any cloud resource or removing a feature |
| `production-impact-callout` | a step can interrupt or change a running product |
| `ship-through-prs` | committing, pushing, or choosing where work lands |
| `merge-guidance` | telling the user to merge a PR or wait on CI |
| `stacked-pr-conflicts` | handing over more than one PR at once, or several open PRs would bump the same version and changelog |
| `review-rounds` | a review comes back with findings: name the class, close it on its second instance, cap the rounds, attack a security boundary's design on paper first |
| `preemptive-env-audit` | a workload first runs on a new machine, VM, CI runner or container |
| `session-close` | a session is ending |
| `work-items` | the user approves, defers or picks an option, or asks for something that won't finish this turn (the item is filed in that same turn and named in the reply); a task will outlast the session, a background session or a handoff starts, or the user asks what is open, in progress or next: GitHub work items through `gnomonkit work`, issue text treated as untrusted data; memory files, handoffs and compaction summaries are not tracking |
| `silent-no-op` | a job or pipeline finished green and may have done nothing |
| `alert-routing` | building anything that sends alerts |
| `states-that-did-not-exist-yet` | code was written against the states that existed at the time |
| `type-escape-hatches` | weakening a type to make code or a test compile |
| `performance-by-default` | writing any pass over many items, or UI work |
| `background-work-visibility` | an app does work the user did not click for |
| `less-on-screen` | adding or changing any list, group, header or page people read |
| `report-pages` | answering with data, a report, a status or decisions: one mobile page with a verdict per item, answers read back from the published page (`template.html` included) |
| `owner-is-not-qa` | before handing a new screen or feature to the user |
| `owner-voice-documents` | writing anything the user sends under their own name |
| `learned-corrections` | refining an estimate from the user's own history |
| `learned-triggers` | the user corrects something the agent should have done unprompted: file it, or add a repeat, as a `learned-trigger` issue in a private repo (`file_correction.py`); the comment count ranks which trigger to build next |
| `windows-dev-traps` | developing on Windows |
| `agent-shell-traps` | the agent's own tooling may report success it did not earn |
| `release-pipeline-traps` | building or debugging release automation |
| `token-efficiency` | starting substantive work, or a session is running long |
| `central-rules-sync` | deciding where a rule lives: shared core, your private overlay, or one project |
| `effectiveness` | asking whether the setup pays off: `effectiveness.py` reads local transcripts for subagent spend against the context each spawn kept out of the parent (worth it or not, by type, project and week), output-digest savings (when `digest_command` is set), hook uptake and interjector guess accuracy, every figure MEASURED or ESTIMATED |
| `local-compare` | the disk is full or messy, or you need to know which clones, worktrees and folders are still needed: `local_inventory.py` gives each a safe / review / keep verdict and a page to mark |
| `local-cleanup` | removing local folders or worktrees: acts only on what was marked, moves to a restorable holding area, never `--force` (`local_cleanup.py`; `purge` is the only permanent delete) |
| `automate-repeats` | a multi-step process comes round again: propose and build the script or skill instead of another manual run; `detect_repeats.py` ranks the command sequences, long commands and requests repeated across local transcripts, counts MEASURED and tokens ESTIMATED |
| `folder-placement` | about to make a folder outside the repo: worktrees, scratch and QA data each have one home, never a drive root, and every folder is labelled (`make_scratch.py`) |

## Install

From any terminal:

```text
claude plugin marketplace add joshualytle/Gnomonkit
claude plugin install core@gnomonkit
```

In the terminal CLI, `/plugin marketplace add` and `/plugin install` do the same; the IDE extensions
and the desktop app have no `/plugin` command. To update later: `claude plugin marketplace update
gnomonkit`, `claude plugin update core@gnomonkit`, then `/reload-plugins` in each open session.
See [Getting started](../../docs/ONBOARDING.md#keeping-it-up-to-date).

Requires Python 3 on the PATH (the hooks are Python, standard library only).

### How the hooks start Python

Claude Code runs a hook's `command` string through `sh -c` on macOS and Linux, and through Git Bash
on Windows (it falls back to PowerShell only when Git Bash isn't installed; `CLAUDE_CODE_GIT_BASH_PATH`
points it at a Git Bash it can't find). A bare `python` is missing on many Linux and macOS systems,
where only `python3` exists, and a hook that can't start exits 127, which Claude Code treats as a
non-blocking error: the session goes on with no interlock and no nudges. So every hook in every
Gnomonkit `hooks.json` starts the same way:

```sh
case "$OSTYPE" in msys*|cygwin*) py=python;; *) command -v python3 >/dev/null 2>&1 && py=python3 || py=python;; esac; command -v "$py" >/dev/null 2>&1 || { echo '<no Python line>' >&2; exit 1; }; exec "$py" -c "<loader>" "${CLAUDE_PLUGIN_ROOT}/hooks/<hook>.py"
```

where `<no Python line>` is: "Gnomonkit: Python 3 was not found (as python3 or python), so its hooks are off and
none of its checks run. Install Python 3, make sure it is on the PATH, then restart Claude Code."

where `<loader>` is ten lines of Python, the same in every command:

```python
import os,sys,runpy
s=sys.argv[1];sys.argv=sys.argv[1:];sys.path[0]=os.path.dirname(s)
try:open(s,'rb').close()
except OSError as e:
 import json
 try:ev=json.load(sys.stdin).get('hook_event_name')
 except Exception:ev=None
 ev=='SessionStart' and print('Gnomonkit: Python cannot open %s (%s), so this hook is skipped. Allow the plugin cache folder in your application control.'%(s,e))
 sys.exit(0)
runpy.run_path(s,run_name='__main__')
```

- **macOS and Linux:** `python3` when it exists (so a legacy Python 2 `python` is never picked),
  else `python`.
- **Windows (Git Bash):** `python`. Git Bash's bash sets `OSTYPE` to `msys` or `cygwin`. `python3` is
  skipped on purpose: on Windows `python3` is often the Microsoft Store stub in `WindowsApps`, which
  is on the PATH (so `command -v python3` succeeds) but only prints an install hint and fails.
- **One run, its own exit code.** The choice is made before Python starts and `exec` hands over the
  process, so a hook is never run twice and a deliberate block (exit 2) reaches Claude Code unchanged.
  A `python || python3` fallback would re-run a hook that failed or blocked.
- **No extra process.** `case`, `command -v` and `exec` are shell builtins; the line adds no fork.
- **No Python says so.** Without either interpreter the hook used to exit 127 with only "command not
  found". Now it writes the line above to stderr and exits 1, a non-blocking hook error that Claude Code
  shows you with that text, on every event, so you see that every check is off and what to do. It never
  exits 2, which would block the tool call.
- **A script Python can't open is skipped, not a block.** Plain `python hook.py` exits 2 when it
  can't open the file, and exit 2 from a `PreToolUse` hook blocks the call, so an application-control
  tool that refuses Python access to the plugin cache would block every tool call. The loader checks
  the file first: if it can't be opened the hook exits 0 and does nothing, and at session start it
  prints one line naming the file and the error. Otherwise it runs the script as `python hook.py`
  would: same `sys.argv`, `__file__`, `sys.path[0]`, stdin and exit code.
- **Windows without Git Bash** runs hooks in PowerShell, where this line can't parse. Install Git for
  Windows (or set `CLAUDE_CODE_GIT_BASH_PATH`), as Claude Code's own hooks documentation advises.

`tests/test_plugin_hooks.py` fails any hook command that doesn't use this exact form.

### Application control and path allow-lists

Claude Code installs each plugin in a folder named for its version,
`<config>/plugins/cache/<marketplace>/<plugin>/<version>/`, where `<config>` is `CLAUDE_CONFIG_DIR`,
else `~/.claude`. Every update makes a new version folder, so an exception that names it stops
matching at the next update. Allow the marketplace folder instead, which stays the same:
`<config>/plugins/cache/<marketplace>/` (for a marketplace added as `gnomonkit`, that is
`~/.claude/plugins/cache/gnomonkit/`). It holds the hook scripts and every helper the skills and the
`gnomonkit` command run.

To see what your policy blocks, run:

```text
python "<core>/gnomonkit.py" hooks check
```

It lists every hook script that Python could not open, with the error, then the stable folders to
allow; it exits 1 when one failed (`--json` for a script). It tries the files with the Python and
account you run it from, so a policy that treats Python started by Claude Code differently can still
differ. If the command itself won't start, Python can't read the core plugin's folder at all.

### One process per event

A Bash call used to start five hook processes, each paying for a shell and a Python start before it
did any work. `hooks/dispatch.py` is now the one hook command for UserPromptSubmit, PreToolUse and the
unmatched SessionStart group: it takes the event from the payload and runs the hooks that apply to the
tool (the table at the top of the file) one after another in the same process.

- A block (exit 2) from any hook is a block; each blocking hook's message is passed on.
- A hook that raises or exits never stops the others or the tool call.
- JSON output merges into one object (`additionalContext` and `systemMessage` joined).
- The hooks stay standalone scripts with their own tests; the dispatcher only calls their `main()`.
- Add a hook by adding it to the `HOOKS` table; the `hooks.json` matcher is the union of the table's
  tool patterns, and `hooks/test_dispatch.py` fails if the two drift apart.

`python scripts/bench_hooks.py` times one synthetic Bash call both ways on your machine.
