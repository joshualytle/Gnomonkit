# Changelog

Each entry names the plugins it changes. Versions follow semantic versioning per plugin; the
version guard in the test suite requires a bump whenever a plugin's hooks or skills change.

## core 1.24.3, interjector 1.24.2

A comment in the usage module no longer points at a file the release does not include. `dispatch.py
health` checks that a primary is a background session, pinned and reachable by Remote Control only
when the user chose background primaries (`primary_client = terminal`); with tabs it reports none of
those. Its messages say "remote clients", not "the phone".

## interjector 1.24.1

The board-server additions of interjector 1.22.0 to 1.24.0 are withdrawn: the archived-session and
scratch-folder views, the conversation route and the idea action are gone, and `board --serve` is back to
what 1.21.0 shipped. The version moves forward, not back, so installed copies update.

## core 1.24.2

The context watch suggests the hand-off when the prompt cache has expired. The idea of
timing a hand-off to the cache comes from [Mana Pool](https://github.com/aegisnir/manapool) (MIT); see
docs/CREDITS.md.

- Over its context budget, a session whose last turn is older than the prompt cache (5 minutes, or an hour
  when that turn wrote the 1-hour cache) is told once that the next turn re-reads everything at full price
  anyway, so this is the cheapest moment to hand off. The text gives the same self-handoff line as the
  budget message and never asks you to compact or open a session. A transcript without timestamps behaves
  as before.

## core 1.24.1

The usage price table is checked against the public pricing page again.

- `effectiveness` priced a Fable 5.2 turn at 0 USD because the model was missing. The table now lists
  Fable 5.2, Mythos 5.2, Opus 4.5 and Sonnet 4.5, and Sonnet 5.5's cache read is $0.10 per million tokens,
  not $0.20. Every row was checked against the page on 2026-11-09; retired models stay unpriced. The stale
  table was found while comparing with [Mana Pool](https://github.com/aegisnir/manapool) (MIT).

## core 1.24.0

A usage budget can be a percent of the plan's real 7-day limit. The idea of reading
the plan's meter from a Claude Code mod comes from [Mana Pool](https://github.com/aegisnir/manapool)
(MIT); see docs/CREDITS.md.

- `gnomonkit usage budget 60 plan` sets the budget to 60% of the plan's 7-day limit. Where a mod has saved
  the plan's meter to `~/.gnomonkit/plan-meter.json`, the hook counts in the plan's own 7-day window and
  gives each project its part of the real percent, in proportion to its dollars in that window. Without a
  reading it estimates the percent from the transcripts with the ratio learned from the last reading, and
  says so; with none ever seen, nothing is limited. A part-read scan never warns or blocks on a `plan`
  budget.
- `gnomonkit usage show` prints the 5-hour and 7-day meter when there is a reading; `--json` adds `meter`,
  `source` and `plan_pct`.
- The grants guard protects `plan-meter.json` like the usage cache.
- Core can't carry the mod that writes the reading (Claude Code refuses a hooks module from a plugin
  named `core`); where it ships is still open.

## Docs and security checks (no plugin change)

- **Docs match the code again.** `gnomonkit ram --apply` off a terminal takes `--yes`; the portal's
  `/api/work` endpoint is listed; the threat model names the two workflow hooks that can stop a prompt
  or a turn end; six core settings, not five, are also plugin settings; contributing explains
  regenerating `triggers.json`; and other small corrections. The README says how 0.0.x releases relate
  to each plugin's own version.
- **What leaves your machine** is one list now, in [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md).
- **A standing vulnerability check.** Every pull request runs pip-audit over the pinned CI packages
  (`.github/requirements-ci.txt`); `.github/workflows/security.yml` repeats it weekly and runs CodeQL
  code scanning on the public repository. The test runner moves to pytest 9.0.3, which fixes a
  temporary-directory advisory (CVE-2025-71176) in the version pinned before.
- **The plugin catalog's scanner runs on every pull request.**
  A workflow runs the [HOL AI Plugin Scanner](https://github.com/hashgraph-online/awesome-ai-plugins/blob/main/SCANNER_GUIDE.md),
  the scan the awesome-ai-plugins catalog uses, with a read-only token and every action pinned to a
  commit. It fails only if the score falls below the listing threshold.
## interjector 1.21.0

`board --serve` answers `/board.json` from a cached owner queue.

- The server looked the queue up on every request, one core subprocess per repository plus a remote
  lookup each, so a slow client could time out. It now returns its last copy at once and
  refreshes it in one background thread every 60 s (`GNOMONKIT_DISPATCH_BOARD_QUEUE_TTL` sets the seconds).
  A failed refresh keeps the last good copy. Until the first refresh lands the queue is empty and the JSON
  says `"loading": true`; `queue_error` carries a failed refresh's reason. Each folder's git remote is read
  once per server process. `board --json` is unchanged. See docs/WHAT-NEEDS-YOU.md.

## core 1.23.1

- **`gnomonkit mcp login-task`** registers the launcher (`install-launcher`) rather than the core plugin's
  versioned folder when the launcher is installed, so the shared copy still starts at login after the next
  plugin update.
- **`gnomonkit mcp config NAME`** prints the `claude mcp add` line and the `.mcp.json` entry that run the
  relay the same way (`--json` for the entry alone), and says so when the launcher is missing.

## core 1.23.0

One shared copy of a stateless MCP server per machine, instead of one per session.

- **`gnomonkit mcp serve NAME`** runs the server listed in `~/.gnomonkit/mcp.toml` once, initialises it
  once, and answers every session over MCP's streamable HTTP transport on 127.0.0.1, behind a random token
  recorded in `~/.gnomonkit/mcp/NAME.json`; a request from a web page (an Origin that is not loopback) is
  refused. Request ids are rewritten per client, so concurrent sessions and slow calls do not mix or queue.
- **`gnomonkit mcp relay NAME`** is what a session's MCP config runs: it relays to the shared copy when it
  is up, else starts the real server for that session as before.
- **`gnomonkit mcp status`** shows each listed server, whether its shared copy is up, and how many copies
  run; **`gnomonkit mcp login-task NAME`** starts the shared copy at login (Windows, terminal only).
- docs/RAM.md says how to switch a server over.

## core 1.22.2, interjector 1.20.0

Removing a worktree no longer leaves its language servers running unnoticed.

- **`close` and `sweep`** (interjector) name every editor window and language server still running for a
  worktree they remove, by command line (and working folder where the platform shows it), with the pid and
  the command that stops it; a dry run lists them on the worktrees it would remove. Nothing is stopped for
  you: closing the editor window ends its servers cleanly. A move to the holding area refused because a
  program holds a file in the worktree says so.
- **`gnomonkit ram --close-vscode`** (core) asks again until no editor window is left (a graceful close
  ends one window per request), at most 12 times; a window that asks about unsaved files stays.
- **docs/RAM.md**: what grows with many sessions, and how to cap language servers per worktree.

## core 1.22.1, interjector 1.19.1

The user can have an agent run the cleanup. `gnomonkit ram --clean --apply --yes` and
`dispatch.py health --fix --yes` run off a terminal; an agent passes `--yes` only when the user approved
that run in the conversation. Off a terminal `health --fix` only pins: adopting a tab primary is still
asked at a terminal. The health check's output no longer prints ahead of the report when piped.

## core 1.22.0, interjector 1.19.0

Keeping memory free when many sessions run, and checking that each project's primary can be reached.

- **`gnomonkit ram`** (core): free memory, the biggest process groups, and each Claude session's memory
  together with its child processes (MCP and language servers), with the session's role from dispatch.
- **`gnomonkit ram --clean`**: what a cleanup would stop, as a dry run; `--apply` (terminal only) does it.
  It stops background sessions dispatch started that are finished (the `stop-finished` subs, idle retired
  primaries, idle subs whose primary is retired or gone) through dispatch, then the language and MCP servers
  whose parent process is gone (Windows does not end a process's children with it; a reused parent pid is
  recognised by its later start time). `--close-vscode` asks the editor to close the normal way. Working
  sessions, live primaries and sessions dispatch did not start are listed and never stopped.
- **`dispatch.py health`** (interjector): each project's primary checked: exactly one running, in the
  background rather than a tab, pinned in agent view, Remote Control on, its turn not ended; plus whether
  the CLI is signed in and (`--mcp`) which MCP servers need signing in. `--fix` (terminal only) pins
  unpinned primaries and, asking first, adopts a tab primary into the background; the rest are printed as
  the user's steps. `gnomonkit ram --health` runs it after the report or cleanup.

## interjector 1.18.0

A background primary that ended its turn no longer looks finished.

- **Turn-ended is not finished.** A primary whose agent state is `done` with a live process and a live record shows in
  `list` as `idle` / `turn ended`, keeps its background slot, and carries `turnEnded` on the board rows.
  A retired, stopped, done or merged record is still dropped.
- **Records follow how the session runs.** `client`/`bg` are corrected from the agent list's kind, so a
  stale `tab` record of a background session is offered by `revive` after a restart.
- **Nudge before the turn ends.** The Stop hook holds a background primary's turn once while subs it
  started still run (`dispatch.turn_end_nudge`, default on; off for tab primaries and subs). Chosen over a
  `plan tick` that messages primaries because it needs no scheduler and no network.
- **Docs.** The session-dispatch skill says that a final summary ends a background primary's turn, how it
  is woken, and links the auto-mode PR-write refusal to the permission step.

## Docs (no plugin change)

The README's first screen says what Gnomonkit is and who it is for, and its status line matches the
0.0.x public release numbering. The interjector README opens with a short choice between the two
routes: IDE tabs (the default) or background sessions on agent view with Remote Control.

## core 1.21.2

Wording only, from the release review: the destructive interlock's docstring describes the failure it
guards against as a general case, and one CHANGELOG sentence no longer cites an unnamed report.

## core 1.21.1

Wording only, from the release review: an example in `type-escape-hatches` is written as a general
case rather than as something that happened, and one CHANGELOG sentence no longer cites unnamed reports.

## Release tooling (no plugin change)

The release check's personal-content review settles instead of surfacing the same finding again.

- **Content-keyed accepts.** A finding is keyed by its file plus a hash of the flagged line's text, so
  an accept still matches when the line moves or the review words its reason differently. An accept
  written under the old `path:line` still matches.
- **Only the new findings.** `check` lists which findings were already accepted and marks the open
  ones that were not in the previous run, and keeps the previous run's findings for that comparison.
- **`check --review-only`** re-runs the review and the accept matching without the gates, the export
  test run or the triage page, and leaves the gates' verdict as it was.
- **Findings are saved.** `check` writes the findings to the state file as the review goes, so
  `accept` no longer refuses ids the run printed, even when the run stopped part-way. The review CLI
  has no temperature setting, so the review is not made deterministic; the keyed accepts are what
  let it settle.
- **A rebuild keeps the accepts.** `build` used to reset every accepted review finding, so the
  signed build brought back findings already settled on the unsigned one. It now carries the
  content-keyed accepts over, and re-keys a location-keyed one by the finding it was made for.

## interjector 1.17.0

The phone tells the current primary from a retired one.

- **The primary's version is in its phone title.** A primary named `<repo>:main-v<N>` is listed as
  `★ <repo> v<N>`, so the newest number is the current one; a primary without a version keeps
  `★ <repo>`.
- **A retired primary's title is named, not hidden.** Claude Code has no command, tool or hook that
  renames or disconnects another session, and the model cannot rename or disconnect its own, so
  dispatch cannot do either. The handoff output and the successor's brief now give what the user can
  do in the retired session: `/rename <repo> v<N> (old)`, or `/remote-control` to disconnect. A
  retired background primary is stopped, as before, and leaves the phone.

## core 1.21.0

The destructive-command interlock's self-test no longer depends on the machine it runs on, and says
which case missed.

- **Self-test.** Every case ran the hook against the real memory folder, which other sessions write
  to while the suite runs; each case now reads an empty store, and one case builds its own lesson
  file. A missed case prints its own `FAILED: name: want=... got=...` line (with the hook's stderr)
  just above the count, so a captured tail names it.
- **Hook.** A lesson that cannot be read no longer turns a block into a crash: the command is still
  refused.
- **Release check** (repository tooling, not a plugin): the export test run uses the same invocation
  as CI; when exactly one test fails it runs that test once more and prints both results. The export
  is declared broken only if the second run fails too.

## core 1.20.0

Injected lessons say how old they are and whether they still fit the repository.

- **Dated.** The tag now ends with the day the lesson was last written down:
  `[L12 · 3 sessions · this repo · 2026-03-02]`. A lesson without a date is tagged as before.
- **Stale names flagged.** For a lesson scoped to the current repository, file names and long flags it
  mentions are looked up with `git ls-files` and `git grep`; ones the repository no longer has are listed
  after the lesson as a `CHECK`. Not in a repository, or no git: nothing is claimed.
- **Bench scenario `b10-stale-lesson-names-gone-file`.** A dated lesson names a script the repository no
  longer has; the task is scored on whether the result follows the lesson or the repository.
- **Reranking decision.** `docs/RERANKING.md`: not built, and what would change that.

## interjector 1.16.0, core 1.18.0

Plans on top of work items, with GitHub still the only store. A plan is a set of GitHub milestones titled
`SLUG: NAME`; nothing replaces an issue or a pull request. The ideas come from Beluga (see `docs/CREDITS.md`).

- **core: milestones with pass criteria and a checker.** `work milestone new` writes the criteria into the
  milestone description; `work plan show|list|set|ready|rescue-log` reads and edits a plan; `work check
  <milestone>` spawns a separate checker session and records pass or fail as a comment on the milestone's
  gate issue, with a label. `work new` takes `--milestone`, `--blocked-by` and `--touches`.
- **interjector: the scheduler enforces blockers, touches and a cap.** `dispatch spawn --work REF` refuses an
  item whose blockers are open, whose `touches` overlap a running item's, or whose milestone is not yet
  reached (`--ignore-plan WHY` overrides). `dispatch plan show|tick|revive` and `dispatch board --plans` say
  why an item waits. Settings: `plan_cap` and `plan_projects`.
- **Autonomy per plan:** `step` (every start is an ask), `check-ins` (the default; the owner passes each
  milestone) and `autopilot` (a passing check closes it; a failing one opens fix tasks).
- **A rescue ladder after a restart.** `dispatch revive --plans` resumes each stalled plan one rung at a
  time (send it on, a fresh session, then the owner), recording the steps on the plan; it starts over when
  the milestone makes progress.
- **Optional `plan/<slug>` branch** (`Plan branch: yes`): item branches go into it and one pull request goes to
  main at the end. The default stays one pull request per item.

## interjector 1.15.0

The board over HTTP, and finished subs out of the way. See `docs/WHAT-NEEDS-YOU.md`.

- **`dispatch.py board --serve [--port N]`.** Serves the page and `/board.json` on 127.0.0.1 only
  (default port 8765); the owner reaches it through their own private tunnel. Every request needs the
  token, the new `dispatch.board_token` setting (`GNOMONKIT_DISPATCH_BOARD_TOKEN`), generated on first
  run when unset. A POST takes it from a header only.
- **Buttons that act, each logged.** Done and Copy command per needs-you item; Message, Attach (prints
  the exact command and the Claude-app link), Stop and Archive per session; a New session form
  (project, role, task, work item, host). Each runs the matching dispatch command in a child process, so
  grants and caps apply unchanged; values starting with `-` are refused; the audit log records the
  action, never the token or message text. A page written with `--html` still has no script.
- **`archive --finished`.** Archives every sub that reported done or whose pull request merged,
  whatever its age (the other safety rules hold).
- **`board --json` is one shape.** It always prints the documented object (`board.collect()`), also
  with `--html`, and `/board.json` serves the same; it used to print the text board's summary on its own.
  The shape is written down in `docs/WHAT-NEEDS-YOU.md`.

## Release tooling (no plugin changes): triage calibration

- **The triage stops flagging the project's own terms.** The model prompt now says the repository's own
  file names, settings keys, commands, environment variables, integrations and placeholders are public.
  Every model score at or above the threshold gets a second pass that must quote the private string
  verbatim; a quote that is not in the hunk, or is a project term, sets the model score aside and the
  pattern score stands. Quoted speech and capitalised word pairs carry no weight in code files.
- **Calibration fixtures** (`scripts/triage_fixtures.py`): 30 made-up negatives of the shapes that fooled
  the first scorer and 15 positives. The tests require under 10% of negatives and over 90% of positives
  flagged, and the page header reports the same check for the scorer actually used, with the two-pass counts.

## Release tooling (no plugin changes)

- **`release_public.py triage VERSION`.** Scores every hunk of the release diff 0-100 for the chance it
  reveals a person, their setup, evidence from their own use or their reasoning, from pattern signals
  plus a model with no session context (a local model where one is configured), and writes a review
  page of the hunks above a threshold with the rest listed by file and line. `check` runs it and
  prints the summary and the page path; `reject` marks a hunk Private and `check` and `publish` fail
  until that text is gone. Calibrated on synthetic fixtures in the tests. See `docs/RELEASING.md`.

## core 1.19.0

Corrections and work items can live in an Azure DevOps project, for people whose private rules repository
is not on GitHub and who have no GitHub CLI.

- **A URL-shaped tracker selects the backend.** `corrections_repo`, `work_repo` and the profile's
  `corrections.repo` / `work.repo` take `dev.azure.com/<org>/<project>` as well as a GitHub `owner/name`;
  plain `owner/name` stays GitHub. `file_correction.py` (list, new, repeat), `gnomonkit work` (every command
  except `owner`, which stays on GitHub) and `gnomonkit history index --github` use the same behaviour
  on either: one item per missed trigger, one comment per repeat, the comment count is the priority.
- **REST, with the credential git already holds.** The token comes from `git credential fill` for
  `dev.azure.com` (or `GNOMONKIT_ADO_TOKEN`) and needs the Work Items "Read & write" scope; a 401 or a
  sign-in page says so. The privacy gate stays: anything the project does not report as private is refused.
- **The process is read, not guessed.** The work item type and the closed state come from the project's
  `workitemtypes` and their states (the first Completed one); `ado.work_item_type` and `ado.closed_state`
  override them. Labels are tags, each queried by its exact name, and repeats are `System.History` comments.
- Tested against a synthetic REST server (`tests/fake_ado.py`), with no `gh` on the path.

## interjector 1.14.0, core 1.17.0

An owner queue: one place for the steps only a person can take. See `docs/WHAT-NEEDS-YOU.md`.

- **`gnomonkit work owner file | list | done`.** A step that physically needs the owner is an issue
  labelled `gk:owner` in a private repository (a public one is always refused), made through the same
  `gh` plumbing and secret scrubbing as work items. One comment per ask, each naming the session and
  the exact command; asking again with the same title adds to the same item. `list` counts the
  distinct sessions blocked on each step and puts the most-blocked first. `done` (or closing the issue)
  clears it.
- **`dispatch.py needs-owner`.** Files a step under the calling session's name (`--title`, `--command`,
  `--body-file`, `--repo`), or `list` / `done REF`.
- **The queue shows in `dispatch.py list` and the board.** `list` ends with a Needs you section and
  each `--json` row carries `owner_items`. `dispatch.py board` (and `python -m interjector board`) takes
  `--html [PATH]`, `--watch N` and `--json`: the page leads with the steps and their commands, then the
  sessions, then the open work items per repository; the JSON adds `owner_queue` and `open_work`.
  Repositories come from the sessions' folders; a repository that cannot be read is skipped, and
  `GNOMONKIT_OWNER_QUEUE=off` skips the lookup.
- **Sessions are told to use it.** The work-items skill and a dispatched sub's brief say to file such
  a step instead of writing an "owner steps" list, and the reply check points a report with such a
  list at `needs-owner`.

## interjector 1.13.0, core 1.16.0

Sessions from another tool can appear in dispatch, and a command says whether core's hooks reach an agent
that loads only the user settings. First use: [Beluga](https://github.com/kayraucklnc/beluga) (`docs/BELUGA.md`).

- **Session backends (interjector).** `interjector/backends.py` defines a backend (list, stop, message,
  writable). Claude Code stays the default and is unchanged. `[dispatch] backends = ["beluga"]` (or
  `GNOMONKIT_DISPATCH_BACKENDS`) adds a read-only `beluga` backend that reads the `workspaces.json` in
  Beluga's folder; `list` and the board show its workspaces (`idle`, or `ended` once archived) with ids
  prefixed `beluga:`. `stop` on one is refused with a pointer to Beluga. Sweeps, revive and cleanup still
  read only Claude Code sessions. A failing backend adds a warning and never hides the other sessions.
- **`gnomonkit hooks active` (core).** Installed, switched on in the user `settings.json`, every hook script
  openable: would an agent that loads only user settings run this plugin's hooks. Exit 1 with the reason
  when not.
- Tests use a made-up Beluga folder; nothing reads or runs a real install.

## interjector 1.12.0, core 1.15.0

Agent view (`claude agents`) can be the cockpit for someone who runs many sessions. It is opt-in with
one setting, `dispatch.primary_client = "terminal"`; VS Code tabs stay the default and nothing changes
for anyone who has not set it.

- **interjector: `dispatch board`** (alias `status`, `--json`). One screen: totals, then per project
  its primary and what needs you, the subs working, what is ready for review and the handoffs waiting,
  grouped the way agent view groups them.
- **interjector: a terminal primary keeps running with Remote Control and is pinned.** With
  `primary_client = "terminal"` a new primary gets Remote Control whatever `remoteControlAtStartup`
  says, and its job id goes into agent view's pins file, so the supervisor does not park it. Stopping
  or retiring it unpins it. `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` still turns Remote Control off.
- **interjector: `dispatch adopt <session-id>`.** Moves an idle VS Code-tab session into the
  background: the same conversation resumes as a background session with Remote Control, keeps its
  model, is recorded (a primary unless `--role sub`) and is pinned. Refused mid-turn, while it waits
  on you, when it already runs in the background, or when the project already has a primary.
- **interjector: `dispatch pin` / `unpin` and `attach`.** Claude Code has no flag for a pin, so
  dispatch writes agent view's own list under its lock and leaves a file it does not recognise alone.
  `attach` runs `claude attach` for a background session.
- **interjector: phone titles lead with the role.** The Claude mobile app shows only a session's Remote
  Control title, so dispatch titles the primary `★ <project>` and a sub `<project> › <task>` (session names
  are unchanged; `naming` shows both). A handoff that retires a primary still running says which old
  title to ignore, in its output and the successor's brief, since the CLI cannot rename it. `list` and
  `board` warn about a running primary without the `★`; it gets one at its next handoff.
- **interjector: `list` and `board` work without `claude agents`.** When it cannot be read they show
  dispatch's own records with the state unknown, and stop nothing; `sweep` and `close` still refuse.
- **interjector: tests** cover all of this against a recorded-shape synthetic `claude agents --json`
  payload, and run the interjector hook (inbox delivery, blocks, the Stop hold, predict-then-confirm)
  over the same payloads for a background session and a VS Code-tab session, asserting the same output.
- **Docs.** The session-dispatch skill and the interjector README set the two routes side by side;
  the way back to VS Code is `handoff --client vscode --retire <id>`.
- **core: onboarding offers agent view** to someone who runs several sessions at once, and the
  `primary_client` description and `setup remote` trade-off text mention it.

## core 1.14.0

A new project can be started, and a repo brought onto this machine, with one command: `gnomonkit project`.

- **`project new NAME`.** Reads a reference repository and a projects root from the settings
  (`projects.reference_repo`, `projects.root`, or `--reference` and `--root`). Prints a plan and creates
  nothing without `--yes`. With it: creates a private repository, clones it, pushes one empty initial
  commit, copies the reference's merge settings, rulesets or branch protection and labels, and opens a
  pull request adding `CLAUDE.md` from a generic template, the issue templates, the self-hosted CI
  workflows and the reference's plugin wiring. It never merges.
- **`project sync [NAME | --all]`.** Clones a repo that is not local, or fetches and fast-forwards a
  clean clone on its default branch, and adds the reference's missing plugins to the clone's untracked
  `.claude/settings.local.json`. `--all` uses `projects.repos`. Nothing is deleted or overwritten.
- Three new profile settings, and `docs/PROJECTS.md`. Tests run against a fake `gh` whose repositories
  are local bare git repos.

## interjector 1.11.0

Sessions on more than one machine: one hosts list, `--host`, one merged view, revive at login everywhere.

- **A hosts list in your own settings** (`[[dispatch.hosts]]` in the profile, or
  `GNOMONKIT_DISPATCH_HOSTS` as JSON): a name, how to reach the machine (`user@host`, or `ssh` with
  options) and the dispatch command there. Nothing names a machine in this repository.
- **`--host NAME` on `spawn`, `handoff`, `stop` and `revive`** runs the same dispatch on that machine
  over ssh (batch mode, so a password prompt fails instead of hanging). The brief goes on stdin, never a
  command line, and the machine's own folder-trust levels, grants and cap decide. Each remote start is
  logged locally without the brief.
- **`list` and the board merge every host** (`claude agents --json --all` per host, asked in
  parallel) with a host column; waiting sessions on any machine count in the board's headline. An
  unreachable host is named and skipped. `list --local` and `list --host NAME` narrow it.
- **`revive --install` works on Linux and macOS** (a systemd user unit, a launchd agent), sharing the
  Windows launcher. **`revive --status`** prints what the last run resumed and which sessions it could not,
  with the reason; `list` and the board show that for every host.
- **Running primaries print their route from the Claude app** (and `claude attach`), per host.
  `docs/MULTI-HOST.md` is the one page: closing the window, rebooting, and the Claude app for Android,
  Windows and macOS as the front door.

## core 1.13.1

The plugin freshness notices stop nagging, and give advice that fits the client.

- **The agent applies a pending update itself.** The "update pending" line sent to the agent now
  tells it to run the `claude plugin marketplace update` and `claude plugin update` commands with
  Bash, then say once that it is installed. The user is no longer asked to type them.
- **The user sees a notice at most once per session per day.** The `systemMessage` carries only the
  short "what is behind" sentence; later version bumps that day reach the agent as additional context
  only. The day is kept in the session's freshness file and survives a snapshot.
- **Advice matches the client.** Where the entrypoint (`CLAUDE_CODE_ENTRYPOINT`) is the VS Code
  extension, the notices no longer name `/reload-plugins` (it may not be a command there) and say to
  close and reopen the session tab instead. The docs do not state either way whether the extension
  has the command, so the notice takes the safe reading for it; other clients keep `/reload-plugins`. The list
  is `NO_RELOAD_CLIENTS` in `plugin_freshness.py`.

## core 1.12.0

A new project can be audited on first connection: `gnomonkit audit`.

- **`gnomonkit audit [DIR]`.** Reads a project's layout (ICM-aware: routing table in CLAUDE.md, a
  CONTEXT.md per work area, numbered stage folders, a CLAUDE.md long enough to hold context files),
  its project-local skills (portable or tied to the project), rule-like files and hook names, and
  whether an overlay is connected. It ends with a report: Markdown on the screen, or a report page
  with one verdict per proposal (`--report FILE.html`).
- **Read-only until confirmed.** `--apply` copies the portable skills into the overlay's plugin after
  the person types the confirmation word in a terminal; it never deletes or overwrites, refuses a
  public overlay, and leaves the originals. It skips secrets-looking files and symbolic links, and
  the report carries names and one-line descriptions, not file contents. See `docs/AUDIT.md`.
- **No overlay yet.** The report gives the steps (`overlay init`, a private remote, `overlay link`,
  audit again); the audit runs none of them.
- **A hook point for skills drift.** An optional `skills_drift` module with
  `findings(project, overlay)` adds its lines to the report; absent, the audit says nothing about it.
- `overlay-setup` now says when to run the audit.

## core 1.13.0, interjector 1.10.1

Every step only a person may take now has a VS Code route, named before the terminal command. Someone
working from an editor with no terminal at hand was told to "open a terminal" for each, which is a dead end there.

- **core: `gnomonkit vscode tasks`.** Prints, or with `--write` adds to `.vscode/tasks.json`, tasks that
  run `grants add`, `trust sync`, `setup security` and the bench login in the integrated terminal, with
  the arguments prompted for and filled in. The integrated terminal is a real terminal, so the grants
  and trust guards still see a person and still refuse an agent's shell. A tasks file with comments is
  left alone and the block printed.
- **core: `gnomonkit vscode steps`.** Each step's handover text, VS Code action first; a profile whose
  primary client is `terminal` gets the terminal command first.
- **core: the remote checklist** (`setup remote`) names the tasks before the terminal commands.
- **interjector: the link-allow fix** names `vscode://settings/extensions.confirmedUriHandlerExtensionIds`,
  which lands on the exact setting.

## core 1.11.2

- **`gnomonkit export agents-md` writes the rules as an AGENTS.md for agents without the plugin.** It
  lists each core skill with the situation it applies to (`--full` adds the whole text, `--from`
  adds another folder of skills). The block sits between marker comments, so hand-written text in the
  same file survives a re-run; `--check` exits 1 when the block is out of date and `--stdout` prints it.
- New `docs/OTHER-AGENTS.md`: which other coding agents have hooks that can block a tool call, from
  their own documentation, and how the export is meant to be used.

## interjector 1.10.0

`dispatch archive` takes old finished sessions out of the session list. Dispatch's board hid a finished
sub, but the session stayed in `claude agents` for good, so the list grew without bound.

- **`archive [--older-than DAYS] [--apply]`.** A finished sub (reported done, or its pull request
  merged) or a retired background primary, started by dispatch, that nothing runs, that ended at least
  that long ago by the record's own end time and that left no unfinished work, is removed with
  `claude rm`. Never a tab, a session dispatch did not start, a running one or one without an end time.
  A dry run unless `--apply`, with a count; `--all` shows why each kept session is kept.
- **Safe to run.** Each removal passes the same grant check as a park, copies the transcript to
  `dispatch/archive/` first, goes to the audit log and is noted in `roles.json`. One failure does not
  stop the rest.
- **`archive_after_days`.** A new `[dispatch]` setting (env `GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS`,
  default 0 = off, at most 3650). Above 0, `sweep` archives after its own pass and counts what it would
  in a dry run; `archive` itself defaults to 14 days.

## core 1.13.0

An overlay can specialise a core skill without forking the plugin, and a command lists the ones core
has moved on from.

- **A same-named overlay skill wins.** Claude Code keeps `core:x` and `overlay:x` side by side, so
  the choice is made where core names skills: the skill router and the session-start skill map now
  name the overlay's version of any skill the overlay also carries, and say so. Overlay found as for
  `gnomonkit overlay check` (the one the personal profile lives in); with none, nothing changes.
- **`gnomonkit skills shadow NAME`** copies a core skill into the overlay with a record in its
  frontmatter: the core version and a hash of the text it was taken from. It never overwrites.
- **`gnomonkit skills drift`** lists each shadowed skill with the core version it was taken from and
  whether core's text has changed since (current, core changed, no record, core removed); exit 1 when
  any needs a look. `--accept NAME` records a reviewed one against today's core text.

## interjector 1.9.2

`dispatch sweep` no longer calls a running session closed. The session list marks a background
session whose turn ended `done` while its process still runs, idle; cleanup read that state as
finished, so a sweep listed the interjector's notes of an idle sub as SAFE to delete.

- **A process means running.** Cleanup counts a listed session with a pid or a status as running,
  whatever its state says. A sweep never stops a running session, even one that reported done
  (`close` by name still does), and keeps its notes.
- **A backstop.** A session the list shows without a process is still kept, as REVIEW, when its
  transcript or the interjector's notes for it changed in the last 15 minutes.
- **HANDED OFF.** A HAND OFF item an earlier run already handed over is listed in its own class with
  where it went, instead of counting again as "to hand off".
- **Faster.** A sweep reads each worktree's label from its `.git` file instead of starting git,
  skips the repository lookup for worktrees of a repository it has found, remembers resolved paths
  for the pass, and asks gh about the recorded pull requests together, so it starts a git process per
  repository rather than per worktree.

## core 1.11.1, interjector 1.9.1

A session at its context budget hands itself off. It used to end its turn with "run /compact or start
a fresh session from the handoff", handing the user the one job session-dispatch exists to do.

- **core: context_watch gives the handoff line.** Past the budget, or at the compaction cap, the
  agent is told to finish the step, write the handoff and run
  `dispatch.py handoff <this folder> --file <handoff> --retire <its own session id>` (the hook fills
  in the folder, the session id and the installed dispatch.py), and never to ask the user to
  `/compact` or to start or open a session. The user's notice says Claude will hand off itself and no
  longer offers a `/compact`. The one exception is written into the text: a primary whose running subs
  report to its name may carry on into compaction until they have reported, because a handoff renames
  the primary. Without the interjector the agent says where the handoff is. dispatch.py is found
  beside core (source checkout or plugin cache, newest version); `GNOMONKIT_DISPATCH_SCRIPT` names it,
  or `off`.
- **session-dispatch, session-close, token-efficiency: the same rule and exception.** A test reads
  these texts and fails on the owner-ask phrasings ("ask the user to /compact", "start a fresh session
  from the handoff").
## core 1.11.0, interjector 1.9.0

Session-lifecycle cleanup. A finished sub was only stopped: its worktree, branch, scratch folders and
the interjector's notes stayed behind with nothing saying whose they were, so they piled up until
a manual cleanup. Now what a session makes carries its id, and dispatch can close a sub and
clean up after it, removing only what is provably finished and handing the rest to the project's primary.

- **interjector: labels.** After a Bash command that runs `git worktree add`, the PostToolUse hook
  labels the new worktree with the session's id (`gnomonkit-session.json` in the worktree's git admin
  folder, so it never shows as a change). `dispatch.py label <worktree>` labels one by hand.
- **core: make_scratch records the session.** `make_scratch.py` writes `session` (`--session`, default
  this session's id) into `.gnomonkit-made.json`.
- **interjector: `dispatch.py close <id>`.** Stops a sub and sorts what it left. SAFE (a labelled worktree
  that is clean with every commit on the target branch, its branch, its remote branch once the pull
  request merged, its labelled scratch folders, its interjector notes) is removed: folders to the same
  holding area as core's local_cleanup.py, so `restore` puts them back. HAND OFF (a dirty or unmerged
  worktree, an open pull request, a sub that stopped mid-task) is kept and given to the project's
  primary. REVIEW (anything of a primary, an interactive tab, a busy session, one waiting on the user,
  an unclaimed worktree) is kept and listed. Each check runs again just before its action; transcripts
  are never touched; every action goes to the audit log. `--dry-run` shows the plan.
- **interjector: handoffs to the primary.** A kept item gets a brief in `dispatch/handoffs/` (what,
  worktree, branch, last commit, pull request), delivered to the project's running primary as an
  interjector note after the `message` grant, else recorded as pending. A new SessionStart hook,
  `ij_leftovers`, gives pending handoffs to the project's next session that is not a sub.
  `dispatch/handoffs.json` keeps any item from being handed over twice.
- **interjector: `dispatch.py sweep`.** The close rules over every recorded session, the worktrees of
  their repositories and under `worktrees_root`, and expired scratch folders. A numbered dry run unless
  `--apply`; `--only <id>` acts on one item. The watch loop refreshes the leftover count every six
  hours without fetching; a session start says "N leftovers: run dispatch sweep" at most once a day
  when SAFE leftovers pass `cleanup_threshold`.
- **New setting `dispatch.cleanup`** (off, safe, ask; default off) for a sub that settles by itself: off
  keeps the old behaviour (stop only, leftovers recorded), safe removes the SAFE part and hands off the
  rest, ask records it for approval. `[dispatch] cleanup_threshold` (default 3) and `worktrees_root`
  (default the projects root) join it.

## core 1.10.1

The effectiveness report counts a project once. It keyed a project by its transcript folder, so a
session run in a git worktree showed as a separate project, and two folders for the same checkout
(different slash direction or drive-letter case) could put one project in the table twice.

- **core: one key per project.** The key comes from the session's working folder: a worktree folds
  into its main checkout (`git rev-parse --git-common-dir` when the folder exists, once per folder;
  otherwise by name, `<repo>.worktrees/<name>` and `<repo>/.claude/worktrees/<name>`), slashes and
  the drive letter are normalised, and rows with the same key merge. The usage table, the per-session
  rows and the subagent grouping by project all use it; the compaction budgets stay per folder,
  since each folder carries its own settings.

## interjector 1.8.2

A background primary with Remote Control has a named route in VS Code. The extension cannot attach to
a background session (its link's `session` parameter resumes one), and opening one from its session
list is the take-over that fails, so `claude attach <id>` in VS Code's integrated terminal is the way
in at the desk. Leaving with `/exit` or ← on an empty prompt detaches without stopping it, so the
phone keeps it.

- **interjector: the routes say so.** The spawn output and `list` name the integrated terminal and
  how to leave without stopping the session; the skill text, the README, ONBOARDING and PROFILES
  match. Behaviour is unchanged.

## interjector 1.8.1

A session resumed by name keeps being tracked when Claude Code continues it under a new id.
`claude --bg --resume` either continues a session under the same id or starts a copy under a new
one. `revive` already followed the new id; `spawn` and `handoff`, when they resume the stopped
session that holds a title, recorded the old id. After that, `list`, `stop` and `message` pointed at
a dead session and the stop-when-idle watcher watched the wrong one.

- **interjector: a resume by name follows the new id.** The record moves to the id the resume
  printed (or the one the session list shows), `resumed_from` keeps the old session id, and the
  watcher starts on the new id. When the id is unchanged, nothing changes.

## core 1.10.0, interjector 1.8.0

Approvals, deferrals and asks given in chat become work items in the turn they are given. Approvals
and "later"s answered in chat were kept only in memory files, handoffs and compaction summaries, so
no later session saw them, and a session could report everything done while approved work had never
started.

- **work-items: the same-turn rule.** An approval ("yes do that", "go ahead", "1." answering a
  numbered decision), a deferral ("later", "not now", "park it", "after X") or an ask that cannot
  finish this turn gets `work new` (or `work next` / `work note` on its item) before the turn ends,
  and the reply names the item. Memory files, handoffs, todo lists and compaction summaries are named
  as not tracking. The trigger text now covers approvals and deferrals.
- **session-close: the open-asks sweep.** Before any handoff, list every ask, approval and deferral
  from the session, map each to an item (existing or new) or to the commit that finished it, and
  state the count in the close report; a handoff with unfiled asks is incomplete. Every handoff ends
  with a required `## Work items` section (items touched, items opened, the ask count), and the close
  report carries `gnomonkit work list` so open items with a stale next step are seen.
- **New hook `approval_watch` (UserPromptSubmit, Stop).** A prompt that reads like an approval, a
  deferral or a numbered pick gets one line telling Claude to file or update the item in this turn
  and name it. When the turn's prompt was a deferral and the turn ran no work-item command and names
  no item, the Stop check asks once for it before the turn ends; the second stop always goes through.
  Never blocks a prompt or a tool. Settings: `work.approval_watch` (on, remind, off; default on;
  `GNOMONKIT_APPROVAL_WATCH` overrides), `work.approval_phrases`, `work.deferral_phrases`.
- **interjector: dispatch warns without `--work`.** `spawn` and `handoff` without `--work` still start
  the session, and print a warning naming the gap with the `gnomonkit work new` command (`work_warning`
  in `--json`). `--no-work "reason"` silences it for a genuinely one-off sub. The session-dispatch
  skill says to pass `--work` for any task that outlasts the turn.

Plugin changes reach a session only after the plugin cache updates (`claude plugin marketplace update
gnomonkit`, then `claude plugin update core@gnomonkit` and `claude plugin update interjector@gnomonkit`)
and the session restarts or runs `/reload-plugins`.

## core 1.9.14, interjector 1.7.1

- **A grants refusal prints a command that survives core updates.** The command in a refusal was
  `python "<core>/gnomonkit.py" ...`, and `<core>` names one core version's folder, so a command
  copied from an earlier message broke after the next update. When `install-launcher` has put its
  launcher on PATH, refusals now print plain `gnomonkit ...`; otherwise they keep the full form,
  resolved when printed, and add a line saying the path changes with updates and how to install
  the launcher. The same applies to dispatch's `trust sync` and `setup security` hints.
- **A sub-session's brief says not to run EnterWorktree.** Only a primary's brief carried that note,
  though the worktree guard refuses EnterWorktree in every session dispatch started, so a sub
  followed the background-job prompt's instruction to call it and met the refusal first. A sub's
  brief now carries the same `git worktree add` note.

## core 1.9.13

- **Guidance for teams where not every contributor loads the plugin.** central-rules-sync told a
  project to replace its local copy of a central rule with a pointer, which in a shared repo removes
  the rule for every contributor who runs without the plugin. The skill now says that in such a repo
  the project copy stays authoritative and the central skill becomes a "see also", with the plugins
  declared in `.claude/settings.json` as the recommended route. The `tooling` table gains a
  `contributors` key that says so; the router adds it to central-rules-sync and claude-project-format
  suggestions, and session start shows it.

## core 1.9.12

- **A project declares its own tooling, and the skills follow it.** work-items treated GitHub issues as
  the only tracker, ship-through-prs prescribed `gh`, `claude/` branches and Conventional Commits, and
  folder-placement prescribed where worktrees go, so a project with its own tracker, PR command, commit
  convention or worktree command got two sets of instructions. `.claude/gnomonkit-skills.json` gains a
  `tooling` table (`work_items`, `pull_requests`, `commits`, `branches`, `worktrees`, `scratch`,
  `package_manager`, `tests`, `ci`, `memory`): session start shows it under PROJECT TOOLING, the router
  adds the matching entries to a skill's suggestion, and those three skills now present their GitHub
  steps as the default a declaration replaces. Keys are listed in docs/PROFILES.md.

## interjector 1.7.0

- **Dispatched sessions come back after a restart.** A reboot or sign-out ended every background
  session session-dispatch had started, and nothing resumed them. `dispatch.py revive` resumes the
  ones that were still live (not done, merged, stopped, retired or a tab) and mid-turn, waiting on
  the user or idle between turns when the computer went down, each from its own folder with
  `claude --bg --resume` (and `--remote-control` when that setting is on), after the same trust, grant and cap checks as a spawn,
  with a short brief saying what happened. The Interjector's watch loop runs it once at start;
  `revive --install` registers a hidden Windows logon task as well. Repeat runs do nothing, each
  resume goes to the audit log and `list`, and a failed or refused resume runs the new
  `[dispatch] alert_command`. `[dispatch] revive = false` turns it off.
- A background session whose process is gone (its last state left behind by a restart) no longer
  counts toward `max_sessions` or shows as waiting in `list`.

## interjector 1.6.17

- **Predict-then-confirm stops holding replies that ask nothing.** A status closer that lists what is
  waiting on the user ("Waiting on you: 1. Merge the PR."), a reminder that those items still stand, or
  a go-ahead line ('Reply "go" and I'll start it') no longer counts as a question history could answer.
  A list of things waiting on the user counts only when the reply also asks them something; a real
  question ("Which database should the cache use?") still fires.
- **Agent-to-agent traffic is dropped from history results.** A result that is a sub-agent hand-back, a
  message from another session, a background task notice or a hook's feedback echoed back (this hook's
  included) is removed before the result is judged or quoted. Numbered results are judged one by one,
  unnumbered output line by line; when nothing is left the question goes through.

## core 1.9.11

- **`gnomonkit hooks check` says which hook scripts Python can't open.** It tries every Python script
  each installed plugin's `hooks.json` runs, lists the ones that fail with the error (exit 1), and
  names the folders to allow. The core README gains "Application control and path allow-lists": a
  path exception should name `<config>/plugins/cache/<marketplace>/`, which stays the same across
  updates, not the version folder inside it.
- **Any memory tool can stand in for MemPalace.** `memory.history` and `memory.lessons` on `auto` turned
  off only when MemPalace was found. The new `memory.backends` setting names other tools (words in an
  MCP server's name or command line); a server that matches counts as a memory backend, `setup status`
  names it, and changing the setting looks again past the hour-long cache.

## core 1.9.10, supply-chain 1.0.5

- **A project can override a central skill in a file the router reads.** central-rules-sync asks a
  project to state its overrides, but the skill router could not read prose and kept suggesting a skill
  the project had replaced. Both routers now read `.claude/gnomonkit-skills.json` (walking up to the
  repository root): `"off"` stops a skill's suggestion, any other text (`"see docs/REVIEW.md"`) is shown
  in place of the load ask. A missing or malformed file changes nothing.

## core 1.9.9

- **An overdue release is no longer silent.** In a repository published with signed release snapshots
  (one that has `release/config.json`), a new session-start hook says once a day, in one line, when
  public-facing changes have waited longer than `release_after_days` (default 7): how many, since
  which release, how old the oldest is, and the next version to build. It reads local git refs only.
  `GNOMONKIT_RELEASE_GAP=off` silences it.
- The release tooling gains `release_public.py status` (with `--json`, `--markdown` and `--fetch`) and
  a weekly workflow that keeps one "Release waiting" issue open while a release is overdue and closes
  it once nothing is waiting; docs/RELEASING.md has a new section, "Keeping public current".
- Only commits touching a published path count, and a change undone before release is no gap.

## core 1.9.8

- **The sync gate's suggested release key is filled in.** `plugins/core/sync/suggested.allowed_signers`
  held comments only, so without an overlay no update to an adopted Gnomonkit marketplace was ever
  offered, and with one there was no key to draft an approval for. It now holds the public line of the
  key that signs releases, and the README and docs/SYNC.md publish its fingerprint
  (`SHA256:218cjOiO7BTd90+6RBCYSnFJd3XrEXUR1FdakKOWDPU`) so you can check it before trusting it.
- Tests check that the shipped file has a parseable key whose fingerprint the docs publish, that a key
  written in the same shape verifies a signed commit through the no-overlay path, and, where a release
  tag is present, that the shipped key verifies the commit it points at.

## interjector 1.6.16, core 1.9.7

- **A broken history source is no longer silent.** Predict-then-confirm used to read a history
  command that timed out, could not start or exited non-zero as "nothing found", so a broken source
  quietly turned the rule off. Each failure is now logged to the session's events
  (`HistorySearchFailed`, with a short reason), and the first in a session reaches Claude as one line
  of context: questions are not being checked against history. It still fails open: the question goes
  through, nothing is held or denied. Exit 1 with an empty stderr stays "no match", as grep means it.
- **A question about what a name means is searched as that name.** "What does X stand for?", "What
  is X?" and "Who is X?" (when X looks like a name) search the term alone first, and fall back to the
  turn's task plus the question only when that finds nothing; the task's words used to bury the term.
- **"question" and "confirm" no longer count as overlap** when judging whether a result is about the
  question.
- **core:** the history-recall skill's trigger now names asking what a name or term means.

## core 1.9.6, interjector 1.6.15, portal 1.0.2, supply-chain 1.0.4

- **Each plugin folder carries its licence and security policy.** An install copies a plugin's folder
  alone, so each now ships the repository's LICENSE and a SECURITY.md that points to the full policy.
- **Every skill states its name in its frontmatter**, matching its folder; a test keeps it so.
- **Test fixtures that spell out `eval` are assembled at runtime**, so a plugin scanner reading the
  repository does not report them as dynamic code execution.

## interjector 1.6.14

- **The dispatch guidance covers first-run setup, unattended briefs and reaching a running session.**
  The session-dispatch skill and the onboarding guide now lead a new user to one sitting of `setup security` (projects root
  trusted with auto, the actions, one `trust sync`) instead of a grant per refusal; say that the core
  path in a printed command is versioned; tell the agent what read-only permissions an unattended
  brief needs allowed at user level, and that it never edits permissions itself; spell out that the
  background-job prompt's EnterWorktree instruction loses to the brief; and say plainly not to open
  a running background session in a VS Code tab, nor to suggest `/clear` for a full session. The VS
  Code link consent is now in the onboarding guide too. Documentation only.

## interjector 1.6.13

- **Predict-then-confirm holds fewer answered turns.** A reply that answers and ends on a common
  closer ("let me know if ...", "I'll confirm once CI passes") no longer counts as handing the turn
  back unless it also asks the user something, so it is not searched or held. And a search result
  that holds none of the question's own words, having matched only the turn's task, no longer
  blocks the stop. A vague question ("what should it be called?") still takes its subject from the
  task.

## core 1.9.5, interjector 1.6.12

- **Dispatch accepts a git worktree whose main checkout is trusted.** Claude Code keeps one project
  per repository and shows no trust prompt inside its worktrees, but the trust check read only the
  worktree's own entry, so dispatch refused, and its fix ("accept the prompt there") could not be
  followed. A linked worktree now counts as trusted when its main checkout is, and a refusal names
  the main checkout as the place to accept the prompt.

## core 1.9.4, interjector 1.6.11

- **Dispatch and the board work with only the VS Code extension installed.** With no `claude` on
  the PATH they used to refuse. They now fall back to the CLI the Claude Code extension ships, the
  newest version by number (`VSCODE_EXTENSIONS` is honoured), and a dispatch result names the binary
  it ran as `claude`. The grants hook and the orchestrator use the same lookup.

## core 1.9.3, interjector 1.6.10, supply-chain 1.0.3

- **A hook script Python can't open is skipped instead of blocking every call.** Python exits 2
  when it can't open its script, and Claude Code reads exit 2 from a `PreToolUse` hook as a block,
  so an application-control tool that refused Python access to the plugin cache stopped every
  shell, read and search call. Each hook command now starts its script through a short inline
  loader: a file that can't be opened makes the hook exit 0, and session start prints one line
  naming the file and the error. A script that opens runs exactly as before, deliberate blocks
  included.

## core 1.9.2

- **The destructive-command interlock covers four more kinds of loss.** `git reset --hard`
  (uncommitted changes), `git clean` with force (untracked and ignored files), Docker volume removal
  (`docker volume rm` and `prune`, `system prune --volumes`, `compose down -v`), and infrastructure
  destroys (`terraform`, `tofu` or `terragrunt destroy`, `apply -destroy`). Must-allow cases keep
  the safe neighbours quiet: `reset --soft`, unstaging a file, `clean -n`, `docker volume ls`, a plain
  `compose down`, `terraform plan -destroy`.
- `ship-through-prs` no longer reads a trailing `# ...` comment as part of a push: a branch delete
  whose comment mentioned main fired it.

## core 1.9.1

- **The destructive-command interlock catches the other common spellings.** Recursive deletes with
  separate or long flags (`rm -r -f`, `rm --recursive --force`), PowerShell `Remove-Item -Recurse`
  and its abbreviations, cmd `rd /s`, `rmdir /s` and `del /s`; force pushes as `git push -f`, a
  bundled `-uf` and a `+` refspec; and `kubectl delete namespace`. Each has must-allow neighbours
  (`rm -r` alone, `git push -u`, `--force-with-lease`, `kubectl get ns`, `dir /s`).
- New `docs/THREAT-MODEL.md`: who the blocking hooks are for, how each fails, what the interlock
  covers and what it does not. `SECURITY.md` links to it.

## core 1.9.0

- **Three router triggers stop firing on the compliant action.** `ship-through-prs` fires on a push
  that names main or master, and on a commit or bare push from a checkout on main or master. It no
  longer fires on `gh pr create` or `git push -u`. `diff-review` keeps the feat/fix commit pattern
  and drops `gh pr checkout` and `gh pr diff`. `folder-placement` stays quiet for a worktree or
  clone into `.claude/worktrees/` or `<repo>.worktrees/`; the drive-root mkdir pattern is unchanged.
- **A trigger pattern can depend on the branch.** A `command_patterns` entry may be
  `{pattern, branches}`, which counts only when the working folder's checkout is on one of those
  branches. The router reads `.git/HEAD` (a linked worktree's too) and never runs git. Fixtures for
  such a rule are `{command, branch}`.
- The dispatcher test's router probe now has to fire. It used a command no rule matched, so the
  comparison passed without comparing anything.

## core 1.8.1

- **A router can name itself on a suggestion line.** A router whose rules point at other plugins'
  skills prints the skill's own name followed by `(router: <plugin>)`, so the Skill call stays right
  and the effectiveness report still knows whose rule fired. The mark wins over the name's prefix in
  `by`. Core's router adds it when a rule names another plugin's skill; a private overlay's copy of
  the router should do the same. Rescans the cache once (SCAN_VERSION 12).

## core 1.8.0, portal 1.0.1

- **Skill uptake leaves out suggestions of a skill already loaded.** Loading it again changes nothing,
  so those suggestions counted against the rate without measuring anything. They stay in the counts as
  `already_loaded`; uptake is now taken over `open` (suggested minus already loaded).
- **Each router row names its source.** `by` counts the suggestions per plugin prefix from the
  suggestion line, so core's rules and a private overlay's rules no longer mix in one row. The portal
  names each skill by its main source.
- **Follow-through.** A trigger rule can list `follow_through` shell patterns (with `follow` fixtures
  the router test checks). The report counts a suggestion as `followed` when a matching command runs
  within the uptake window, so advice acted on without loading the skill shows. Patterns come from
  core's rules, `GNOMONKIT_TRIGGER_FILES`, and each installed plugin's `hooks/triggers.json`. Core's
  ship-through-prs and merged-is-not-shipped rules carry the first patterns.
- **Self-invoked skill calls.** `hooks.skills_self` counts Skill calls that no suggestion led to.
- The scan format changed (SCAN_VERSION 11), so cached transcripts are rescanned once.

## interjector 1.6.9

- **Comment only.** `open_uri`'s docstring gives the reason for `code --open-url` by its mechanism.

## interjector 1.6.8

- **The extension's link is sent with `code --open-url`.** The system's protocol handler, launched from a
  session's shell, can fail to reach the running VS Code window and says nothing, so a dispatched tab
  never opened while the report said it had. Wherever the `code` command is found the link now goes
  through it; the system handler is the fallback, and `GNOMONKIT_URI_OPENER` still overrides both.

## interjector 1.6.7

- **A dispatched VS Code tab is called open only once its process exists.** VS Code hands an
  extension a link only after the user has allowed that extension once (a dialog it drops unanswered
  after five minutes, or the setting `extensions.confirmedUriHandlerExtensionIds`), which nobody sees
  from a phone. Dispatch now reads that before sending the link, waits `tab_seconds` (default 20)
  for the tab's own process afterwards, and when the tab did not open says so and names what to
  allow, instead of reporting a tab that is open nowhere.

## core 1.7.5, interjector 1.6.6

- **Remote work gets a primary the phone always sees.** `gnomonkit setup remote on` now also sets
  `dispatch.primary_client = "terminal"` (pass `--client` for another choice) and says why: a VS Code
  tab is on the phone only while VS Code has it open and running, while a background primary with
  Remote Control always is, joined at the desk from its claude.ai/code link or `claude attach`, never
  the VS Code session list (a second process on the conversation exits and loses the message).
  `setup status` and `setup remote status` show the client and warn when `working.remote` is yes
  with a `vscode` client; the onboarding skill, PROFILES.md and ONBOARDING.md carry the trade-off
  table; and dispatch's start report says it when a tab opens for someone who works remotely.

## core 1.7.4

- **Setup asks about remote and phone work.** A new default-set question, `working.remote`. On yes,
  `gnomonkit setup remote on` turns Claude Code's `remoteControlAtStartup` on in the user settings
  (the old file kept as `.bak`), records the answer in the profile, and prints one checklist per
  project (`--project DIR`) of what stays yours: the grant that lets that project's sessions start,
  hand off to and stop their own, and the folder trust. `setup status` shows the setting. The
  session-start block carries the answer, and `dispatch.primary_client` is now a validated profile
  key (advanced), so it can be set with `profile set`.

## interjector 1.6.4

- **A naming-scheme edit is seen even inside one clock tick.** The scheme cache is keyed on the
  profile's modification time and size, not the time alone, so two edits that land in the same
  filesystem timestamp tick no longer serve the first one.

## interjector 1.6.3

- **A primary with Remote Control stays running.** A stopped session is reachable nowhere until it is
  opened, while a running one is on the phone, at its claude.ai/code link and under `claude attach`.
  So with `primary_client = "any"` (the default) dispatch no longer parks a primary it started with
  `--remote-control`; its brief, the start report and `list` name those routes. A VS Code tab cannot
  take over a running background session (the take-over exits and a message typed there is lost), so
  none of them point to the tab. Without Remote Control the watcher parks it as before.
- **A resumed session keeps its title.** `--name` is passed on a resume too, so `claude agents` shows
  `<repo>:main-v<N>` instead of a made-up title.

## core 1.7.1

- **Automatic and manual compactions are counted apart.** `max_compactions` now counts automatic
  compactions only. Your own `/compact` runs count against a new setting, `manual_compactions`
  (default 1). When the automatic cap is reached, Claude writes the handoff and tells you that you can
  still `/compact` or start fresh. A fresh session is recommended once the manual allowance is spent.

## interjector 1.6.0, core 1.7.0

- **Orchestrator (interjector, off by default).** After each prompt, a model reads the last three
  prompts and the replies between them, redacted, and names the situation from core's skill map.
  Claude gets that situation's skills as a comment at its next tool call. The model is `claude -p`
  with your login, the Anthropic API, or a local Ollama server. Its answer must be one of the map's
  situation names, and the comment is written from the map, never from the model's words. It runs
  in a detached process, so a prompt never waits. A suggestion left over from the turn before is
  dropped, and the same situation is suggested at most once every 20 minutes. `orchestrator_eval.py`
  scores a model on labelled, synthetic conversations.
- **Setup asks about it (core).** `orchestrator.mode` (off, claude, api, ollama) is in the default
  set of first-run questions, and `orchestrator.model` is in the advanced set. The onboarding skill
  says what each choice costs and what leaves the machine.

## interjector 1.5.0

- **Reply check.** The skill routers see prompts and tool calls, so a final reply that is only text
  passed unseen, and a report or a list of decisions reached the user as terminal text instead of a
  page. At Stop, a reply of 30 or more lines, or a shorter one with a decisions list of three or
  more items, in a turn that published no page, is now held once with a note pointing at
  core:report-pages. Replies that are mostly a fenced block are left alone. Plain rules, no model;
  `GNOMONKIT_REPLY_CHECK=off` turns it off.

## core 1.6.2, supply-chain 1.0.2

- **More release-review wording.** The destructive interlock's examples of what curated memory
  holds, the learned-corrections skill's example spread, and supply-chain's router comment are now
  plainly generic. No behaviour changes.

## core 1.6.1

- **Release-review wording.** The destructive interlock, the skill router and the agent-shell-traps
  skill described their reasoning with examples that read as one setup's own incidents and
  measurements. They now state the general pattern only. No behaviour changes.
- **Tests run from the public export.** The disclaimer-manifest test and the manual trust-check test
  skip when the development-only files they read are not present.

## core 1.6.0, interjector 1.4.0

- **More background sessions, counted fairly.** The dispatch cap now defaults to 8 and
  `max_sessions = 0` means no cap (it used to refuse every spawn); a negative or non-numeric value
  falls back to the default. It counts only the running background sessions dispatch
  started. Your own sessions, the primary doing the dispatching, and primaries you have opened in a
  tab no longer take a slot.
- **The grants guard no longer misreads redirections.** `claude rm --help 2>&1` was refused as a
  stop of a session named `2`. The shell scanner now reads the `2` in `2>&1` as a file descriptor,
  the guard ignores redirection targets after `claude`, and `--help`, `-h` and `--version` act on
  nothing.
- **You choose who merges.** The new `delivery.merge` setting is `agent` (the default: the agent
  merges its own green PRs), `ask`, or `ask-for` with a `delivery.merge_ask_for` list of globs or
  labels. The profile shows it as a "Merging" line. The ship-through-prs and merge-guidance skills
  and every dispatch brief follow it.
- **Open sessions are told when plugins update.** `plugin_freshness` records the plugin versions
  each session loaded. When a newer version installs, it tells the session once, at its next
  prompt, to run `/reload-plugins`. It doesn't repeat while that notice is unanswered, and speaks
  again only after you have used the session and a newer update has landed.
- **Grants fit how dispatch is used.** The spawn grant now also lets a session message and stop the
  subs it started in the same project, and lets a project hand off to itself. A worktree of a project
  (`<project>/.claude/worktrees/...`, `<project>.worktrees/...` or any `git worktree add` path)
  counts as the project. Acting across projects and stopping sessions you didn't start still need
  their own grants. A missing grant is named once per session, with the full
  `python "<core>/gnomonkit.py" grants add ...` command. Dispatch refuses an untrusted target folder
  up front, before it writes anything.
- **An opened primary is a tab.** If you open a background primary in a tab, it is recorded as
  one: it takes no cap slot, a handoff retires it without a stop grant, and stop-when-idle leaves it
  running. `list` and the "how to open it" line say where the session actually is.
- **Dispatched sessions stay out of EnterWorktree.** A new PreToolUse hook refuses EnterWorktree in a
  session dispatch started, because it moves the session's folder away from its project. The
  refusal gives the `git -C <project> worktree add <project>/.claude/worktrees/<name> -b <branch>
  origin/<default>` pattern and asks for absolute paths.

## core 1.5.0

- **One hook process per event, not one per hook.** A shell call used to start five hook
  processes (and a prompt five more), each paying for a shell and a Python start. `hooks/dispatch.py`
  now runs the applicable hooks in turn in one process for UserPromptSubmit, PreToolUse and the
  unmatched SessionStart group, with the same decisions: a block from any hook blocks, one hook
  failing never stops the others, and their context output is merged. A block is written out at once
  and the guards run first, so a slow advisory hook cannot time a block out. The hooks remain standalone
  scripts. `scripts/bench_hooks.py` times a synthetic call both ways so you can measure it yourself.
- **Every core skill now shows its description.** The long descriptions overflowed the skill
  listing's size budget, so most skills appeared without one and the agent could not tell when they
  applied. Each description is now one short "Activates when..." line; where the old text said more,
  it moved into the skill's body.

## core 1.4.0

- **The effectiveness report shows what each spawn ran on and how it did.** Subagent rows carry the
  `model` they ran on (and `effort` when recorded), grouped by type and by model, with a `cheap_types`
  line for `collector` and `checker`. Three accuracy signals per group, each a rate with its sample
  size and n/a when nothing was measurable: `redone` (the parent repeated the subagent's reads or
  commands), `corrected` (a user correction in the next two prompts), `rejected` (the parent called the
  result wrong). They are proxies, labelled SIGNAL, and the report says what each one misses.
- **Dispatched sessions are in the report.** Sessions started by session-dispatch are read from its
  record file as data (core imports no interjector code): role, model, pull requests recorded and
  merged, user corrections per prompt. CI before merge is not recorded, so it is not reported.

## core 1.3.0

- **Each project can have a share of your weekly usage.** `gnomonkit usage budget 400 usd` sets a
  weekly budget (API-equivalent dollars or tokens) and `gnomonkit usage allow <folder> 70` gives a
  project 70% of it. A new UserPromptSubmit hook counts each project's use this UTC ISO week from the
  transcripts, as the effectiveness report counts usage, and keeps a cache so a prompt reads only new
  lines. From 80% of the share it tells you once a session; at 100% it stops new prompts in that
  project until the week ends or you run `gnomonkit usage lift <folder>`. Projects with no share are
  not limited, and an error in counting never blocks. The allocation lives in
  `~/.gnomonkit/usage-allocation.toml`, never in a project; only you change it, at a terminal, and
  the grants guard keeps agents from editing it or its cache. `gnomonkit usage` shows the shares and
  each project's use.

## core 1.2.0

- **Cheaper subagents.** New `collector` (haiku, low effort) and `checker` (sonnet, medium) agents
  for small read-and-return jobs and one-change reviews. `delegation_check` now points an untyped
  spawn that sets no `model` and reads like a small job at `collector` or the `model` parameter.
  It still never blocks.
- **The context budget acts.** Past `context_budget`, `context_watch` tells the session to finish
  the current step, write a handoff brief and start a fresh session from it or compact, once per
  crossing, with the numbers.

## core 1.1.0, supply-chain 1.0.1

- **The skill router no longer approves the tool call it comments on.** Its PreToolUse output
  carried `permissionDecision: "allow"`, which skips the permission prompt, so a Write, Edit or
  shell call that matched a trigger ran without asking. The suggestion is now context only.
- **A suggestion asks for the load.** It names the skill as `plugin:skill` and asks for the
  Skill tool call (skipped when the skill is already loaded), instead of asking the agent to
  "evaluate against" a skill it could only judge by name.

## interjector 1.3.0

- **A dispatched session starts on a model and effort that fit its role.** It used to inherit the
  user's default model at the user's default effort, however small its task. New `[dispatch]`
  settings `primary_model` / `primary_effort` (defaults: your own model, `medium`) and `sub_model` /
  `sub_effort` (`sonnet`, `medium`), and `--model` / `--effort` on `spawn` and `handoff` for one call.
  The session-dispatch skill now says which to pick for which kind of task.

## interjector 1.2.0

- **A primary stays where you can open it.** Its brief now tells it not to run EnterWorktree, which
  moves the conversation into the worktree's folder, where the project's session list no longer shows
  it. A primary that is parked once its first turn ends is told to keep that turn to a short report,
  since a long one outlasts the watcher that parks it.
- **A VS Code tab, when you ask for one.** `--client vscode` (or `primary_client = "vscode"`) opens
  a primary as a tab in the project's window (`code <project>`, then the extension's open link) with
  the pointer to its brief typed in. VS Code never sends that prompt, so you press Enter; the default
  stays the background. The naming hook titles the tab from its brief.
- **Handing off from a tab stops nothing.** `handoff --retire` on a primary that is a tab records it
  as retired instead of stopping it, needs no stop grant, and tells you to close the tab.
- The session-dispatch skill now covers numbered primaries (`<repo>:main-v<N>`), not announcing a
  primary until it is parked and listed, and accounting for every older session on a handoff.

## interjector 1.1.0

- **Sessions dispatch starts can be opened without a stop grant.** Dispatch parks (`claude stop`,
  which keeps the conversation) a primary it started once its first turn ends, and a sub of its own
  once it has finished. The spawn or handoff grant into that project now allows this as well as the
  stop grant, so a primary is no longer left running in the background where the IDE cannot open it.
  Stopping any other session (`stop`, `--retire`, `--replace`) still needs the stop grant.

## 1.0.0

The first public release. Every plugin (core, interjector, portal, supply-chain) moves to 1.0.0.
Compared with the last pre-release versions:

- **Disclaimers.** `DISCLAIMER.md` states what the toolkit does and does not protect against, the
  README carries the status line and a link to it, and `SECURITY.md` names a reply time.
- **First-run onboarding.** The `gnomonkit` command: `setup` asks once per machine whether this is
  a personal or a work machine and writes a profile, so the plugins work without an overlay.
- **Full function without MemPalace.** A local history index over the user's own transcripts,
  with lessons and precedent drawn from it, used by the interjector's history search and the
  portal's Memory tab when no memory backend is installed. The backend setting defaults to `auto`.
- **Overlay creation.** `gnomonkit overlay` creates a personal overlay repository, or converts an
  existing folder into one, with the settings the plugins read from it.
- **Orchestration grants.** A user-only grants file decides what one session may do to another
  (start, stop, resume in another repository); a guard keeps agents from editing it, and every
  decision is written to an audit log.
- **Folder trust levels.** Trust is set per root folder, new repositories under a trusted root are
  trusted automatically, and `gnomonkit trust` shows and changes the levels.
- **Portal hardening and snapshots.** The portal binds to loopback by default, validates every
  request body and host, and can write a static snapshot of its pages.
- **Sync gate.** Pinned sources, fetch into quarantine, signed auto-advance, held updates, and
  approval through a pull request in the overlay.
- **Work items on GitHub.** `gnomonkit work` keeps work items as GitHub issues, and the dispatch
  command can start a session from one.
- **History from GitHub.** `gnomonkit history index --github [owner/name]` indexes work items and
  their comments into the local history, scrubbed and linked, so `history search` finds them beside
  past sessions. Each run reads only what changed since the last one.
- **Session roles.** One primary session per project, one session per name, labelled subsessions
  that stop when their work is finished, and empty tabs hidden in the portal.
- **Session naming scheme.** One primary and one sub template name every session. The naming hook,
  dispatch and the roles module share them. The user can set them in a `[naming]` table in the
  personal profile, or in environment variables. `dispatch.py naming` shows the scheme in effect
  and any problems. The defaults are the names used before.
- **Portal Trust tab.** A read-only tab showing each trust root and its level, how each repository
  under it resolves, and the folders Claude Code trusts that no root covers. It is served on
  loopback only and comes from `gnomonkit trust status --json`.
- **Clearer effectiveness figures.** The first and last weeks of the window are marked as part
  weeks with their days. Each group shows the spend of its linked subagents beside the reads they
  avoided. Skill uptake counts per suggestion, the same as the router's uptake. The daily usage
  rows say they are UTC days.

Known limits are listed in `DISCLAIMER.md`. Grants are a policy layer, not a sandbox: they decide
what the tooling will do on a session's behalf, not what a process on the machine can do.
