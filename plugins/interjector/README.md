# interjector (opt-in)

> Provided as is, without warranty; see the [disclaimer](../../DISCLAIMER.md). Sessions it starts
> run with your account, your credentials and your permissions.

Step into a running Claude Code session, and have a watcher do it for you.

Agents follow what is pushed to them and skip what they would have to go and look up. The
Interjector pushes: it records what a session does, and you or a watcher can step in at the
session's next step. It also stops Claude from asking you something your own history already answers.

## Pick your route

- **IDE tabs (the default).** Each session is a tab in your editor; you type in the tab. Nothing to set up.
- **Background sessions on agent view with Remote Control (opt-in).** For people running many sessions at
  once: sessions run in the background, are listed in agent view and can be reached from your phone.

How each works is in [Two routes: VS Code tabs or agent view](#two-routes-vs-code-tabs-or-agent-view),
and the commands are under [Dispatch sessions from the one you are in](#dispatch-sessions-from-the-one-you-are-in).

## What it does

| | Delivered | When |
|---|---|---|
| **comment** | a note added to Claude's context, labelled with who sent it | before or after the next tool call |
| **block** | the next tool call matching a pattern is refused, with your reason | when that call is attempted |
| **hold** | Claude may not end its turn; it continues with your note | when it tries to stop (once per turn) |
| **predict-then-confirm** | before a question reaches you, your history is searched; if it has an answer, Claude is told to act on it or ask as a guess naming it. Only whole passages are offered: a result of at least eight words (its source line not counted) whose last line ends a sentence (not a colon), cut off at neither end (no `...` or ellipsis, not cut by the output limit; a search snippet's `...` marks a window, and the whole sentences inside it are what is judged), and holding one of the question's own words (two of the question's and task's words together when the question names too little). Anything else is dropped, and with nothing left the hook stays silent: a fragment never holds the turn. A question about what a name or term means ("what does X stand for?", "who is X?") is searched as that term alone first. Results that are agents talking to each other (a sub-agent hand-back, a message from another session, a hook's feedback echoed back) are dropped before anything is judged or quoted. A history source that fails (timeout, non-zero exit, won't start) is logged and Claude is told once per session that questions are not being checked; the turn is never held for it | at AskUserQuestion, and when a reply hands the turn back with a question or a waiting line ("tell me", "unless you"); a closer like "let me know", or a list of what is waiting on you, counts only when the reply also asks you something; a go-ahead line (Reply "go" and I'll start it) never does |
| **reply check** | a final reply that reads as a report (30+ lines, or a list of decisions for you) in a turn that published no page is held once, pointing Claude at core's report-pages skill; a reply that is mostly a fenced note is left alone. `GNOMONKIT_REPLY_CHECK=off` turns it off | when it tries to stop (once per turn) |

Notes land at the next tool boundary. A tool that is already running is never cut short; to stop a
session outright, use `claude stop <id>`.

## Install

From any terminal:

```text
claude plugin marketplace add joshualytle/Gnomonkit
claude plugin install interjector@gnomonkit
```

In the terminal CLI, `/plugin marketplace add` and `/plugin install` do the same; the IDE extensions
and the desktop app have no `/plugin` command. To update later: `claude plugin marketplace update
gnomonkit`, `claude plugin update interjector@gnomonkit`, then `/reload-plugins` in each open session.
See [Getting started](../../docs/ONBOARDING.md#keeping-it-up-to-date).

Requires Python 3 on the PATH (standard library only).

## Step in yourself

From the plugin folder (`python -m interjector --help`):

```text
python -m interjector sessions
python -m interjector say   --session latest "check the migration name before committing"
python -m interjector block --session latest --match "git push" "don't push until I've looked"
python -m interjector hold  --session latest "also update CHANGES.md"
```

`--session` takes `latest`, a full session id, the 8-character id `dispatch.py list` and the board show,
or a session title. A note for a primary that a handoff retired is delivered to that project's current
primary instead, and says it was redirected.

`--match` is a regex tested against `<tool> <command or path>`. Leave the tool name out unless you
need it: on Windows Claude runs shell commands through its **PowerShell** tool, elsewhere **Bash**, so
`"git push"` catches both while `"Bash git push"` misses every Windows session. Use
`"(Bash|PowerShell) ls\b"` when you do want to name the tool.

Run by you, these change nothing about permissions. Run by Claude from inside a session, they need an
orchestration grant for `message` into the target session's project
([below](#dispatch-sessions-from-the-one-you-are-in)); a session `claude agents` doesn't list is
refused, and nothing is queued.

## How well does predict-then-confirm guess?

Your next prompt after a guess is logged as your answer to it.

```text
python -m interjector guesses                         # each guess, what history said, what you replied
python -m interjector guesses --html review.html      # a page to mark each guess Right or Wrong
```

The page saves your marks in the browser and copies them out as a block to paste back; published as a
claude.ai artifact with a database, it saves them with the page.

## Try it live

`python live_test.py` runs six short real sessions (comment, block, hold, watcher, predict, pairing)
and checks what actually happened. It spends a little usage; it never runs in CI.

## The watcher

```text
python -m interjector watch            # all sessions, every 5 s
python -m interjector watch --once     # one pass
```

v1 rule: a command that fails three times in a session gets one comment asking Claude to change
approach or explain. At most 3 watcher comments per 10 minutes per session.

## The orchestrator (off by default)

The routers match commands, paths and phrases in one prompt. They can't tell that a conversation has
moved on to shipping, or to writing something up for someone. After each prompt the orchestrator
gives a model the last three prompts and the replies between them, redacted, and asks which situation
of core's skill map the conversation is in. If it names one, Claude gets a comment listing that
situation's skills at its next tool call.

- **Pick the model in setup**, or with `gnomonkit profile set orchestrator.mode=<mode>`:
  - `claude`: `claude -p` with your own login, with no settings, tools, hooks or MCP servers loaded.
    It counts against your plan.
  - `api`: the Anthropic API. The key comes from `ANTHROPIC_API_KEY` in the environment, never from
    the profile. The redacted messages leave your machine.
  - `ollama`: a local Ollama server. Only loopback URLs are accepted (`GNOMONKIT_OLLAMA_URL`, default
    `http://127.0.0.1:11434`), and you name the model in `orchestrator.model`.
- **`orchestrator.model`** overrides the model. The default for `claude` and `api` is Haiku. `GNOMONKIT_ORCHESTRATOR_MODE`
  and `GNOMONKIT_ORCHESTRATOR_MODEL` override the profile.
- **The model can only pick a name.** Its answer must be exactly one situation from the map, or it is
  dropped. The comment is written from the map, never from the model's words. Text in the
  conversation that tries to steer the model can at worst produce the wrong suggestion.
- **Your prompts never wait on it.** It runs in a background process. A suggestion not delivered
  before your next prompt is dropped. The same situation is suggested at most once every 20 minutes,
  within the comment budget above.
- **Measure before you trust it.** `python orchestrator_eval.py --mode <mode> [--model <m>]` scores a
  model on 25 labelled, synthetic conversations, and each case is one real call. Each decision is
  logged without any conversation text to `orchestrator.jsonl` in the session folder.


Running several sessions at once, you lose track of which is which and which one is waiting on you.

**Names.** Every session is titled `<repo>:<task>` unless you set a scheme of your own (below). At start it gets `<repo>:new-session`; your first
real prompt replaces that with a short slug of the task, made by plain rules (no model), at most 40
characters: "please fix the login redirect bug" becomes `myrepo:fix-login-redirect-bug`. The repo is
the git top level of the session's folder; a linked worktree is `repo@branch`, and outside git it is
the folder name. Slash commands and filler-only prompts keep the placeholder until a prompt says
something.

A title you chose (`claude --name`, `/rename`) is never replaced: the hook only fills in a missing title
or its own placeholder. Nothing is written to disk; secrets are redacted before the slug is made. Turn it
off with `GNOMONKIT_SESSION_NAMES=0`. Titles only apply to sessions started after the plugin is installed
or updated.

**Your own scheme.** The names come from two templates, one for a primary (a session you talk to,
including every session you open yourself) and one for a sub (a session another session started for one
task). The defaults are the names above: `{repo}:{task}` and `sub:{parent}/{task}`. To change them, add
a `[naming]` table to your personal profile ([PROFILES.md](../../docs/PROFILES.md)):

```toml
[naming]
prefix = "gk"
primary = "{prefix}-{repo}:{task}"
sub = "{prefix}-sub:{parent}/{task}"
```

The fields are `{repo}`, `{task}`, `{role}` (`primary` or `sub`), `{date}` (today, `YYYY-MM-DD`),
`{prefix}` (the `prefix` setting, up to 24 letters, digits or `. _ @ # + -`) and, in `sub` only,
`{parent}`. `GNOMONKIT_NAMING_PRIMARY`, `GNOMONKIT_NAMING_SUB` and `GNOMONKIT_NAMING_PREFIX` win over the
file. Both templates need `{task}`, two of `{repo}`, `{task}` and `{parent}` need text between them, and
the two must be told apart (the text differs, or both use `{role}`), so every title reads back into its
parts. A scheme that breaks a rule is not used at all: the defaults are, and
session-dispatch's `python dispatch.py naming` says why. It also shows the scheme in effect and a sample of each name.
Titles made before a change still read as what they are, so the board and dispatch keep telling subs
from primaries. With `{date}` in a template, a task started on another day is a new name, so dispatch
starts a new session instead of resuming the old one.

**The board.**

```text
python -m interjector board                 # write the page once and print where it is
python -m interjector board --watch 5       # rewrite it every 5 s; the open page reloads itself
python -m interjector board --json          # the same data for scripts
python -m interjector board --out FILE      # somewhere else (default: board.html in the folder below)
python -m interjector board --all           # also empty tabs and finished, stopped sub-sessions
```

One local HTML file, no server. Each card shows the session's title, its state (**Needs you**, busy,
idle, or ended for a finished background session), what it is waiting for (a permission prompt, input
needed, ...), the repo, branch, worktree or main checkout, how many files are dirty, and its last
activity. Sessions are grouped by project (a linked worktree with its repository), the project with a
session waiting on you longest first; in each project the primary comes first and each sub-session is
indented under the session that started it (see [roles](#roles-one-primary-per-project-subs-that-stop-when-finished)).
Empty tabs (a session with no prompt yet, usually an IDE tab opened and left) are left out behind one
line, "2 empty tabs: close them in your IDE".

Sessions come from `claude agents --json --all`, the supported way to read session state from outside
Claude Code, so terminal, VS Code and background sessions all appear. Git adds the rest. Last activity
is the Interjector's own event log time for that session; under `--watch` it is also when the state
last changed. If `claude` is not on the PATH, the board and session dispatch use the CLI that the
Claude Code VS Code extension ships (`resources/native-binary` in the newest
`anthropic.claude-code-*` folder under `~/.vscode/extensions`, or under `VSCODE_EXTENSIONS` when set),
and dispatch names the path it used. If neither exists (or the CLI fails), the page says so instead
of crashing. `GNOMONKIT_CLAUDE_CMD` (a JSON list) points both at a different executable.

## Dispatch sessions from the one you are in

A primary a handoff retired that you still have open forwards what you type into it: the prompt hook (`ij_retired.py`) sends your words verbatim to the project's newest running primary through the same message grant as `say`, and tells you where they went. A busy successor gets them as a note and the retired session spends no turn; an idle one is woken by the retired session's single SendMessage. With no running successor or a refused grant you are told the words were not forwarded and why. `GNOMONKIT_RETIRED_FORWARD=off` turns it off and empties the queue's list of stopped sessions (the queue also ignores a list no pass has
rewritten for six hours).

The `session-dispatch` skill lets Claude start and replace sessions for you, so you can run several
projects from one conversation, including from your phone through Remote Control.
`skills/session-dispatch/dispatch.py`:

```text
python dispatch.py list                                            # open sessions by project, primary first
python dispatch.py board                                           # one screen: needs you, working, review, handoffs (or: status)
python dispatch.py adopt <session-id>                              # move an idle VS Code-tab session into the background
python dispatch.py pin <id>                                        # keep a background session in agent view (unpin <id> undoes it)
python dispatch.py attach <id>                                     # claude attach, for a background session
python dispatch.py spawn shop --task "fix checkout totals" --prompt "..."     # or --prompt-file F
python dispatch.py handoff shop --task "finish export" --file handoff.md --retire <id>
python dispatch.py stop <id>                                       # claude stop, after the grant check
python dispatch.py spawn shop --task "..." --dry-run               # show the command; start nothing
python dispatch.py spawn shop --work demo/shop#12 --prompt "..."   # a GitHub work item goes in the brief
python dispatch.py spawn shop --role primary --task "release"      # the project's primary (one at a time)
python dispatch.py spawn shop --task "..." --replace               # stop the session holding the title first
python dispatch.py done [--pr N]                                   # a sub says it has reported
python dispatch.py pr N                                            # a sub records its pull request
python dispatch.py stop-finished [--dry-run]                       # stop the finished subs now
python dispatch.py naming [--json]                                 # the session naming scheme in effect, with sample names
```

Two separate permissions, both yours to give (see
[Getting started](../../docs/ONBOARDING.md#before-claude-starts-sessions-for-you-two-separate-questions)):

- **Orchestration grants: may a session in this project act in that one?** Asked from inside a
  Claude Code session, spawn, handoff and stop check `~/.gnomonkit/grants.toml` first, before the
  cap, folder trust or the brief; so do `say`, `block` and `hold` (the `message` action). Default
  deny: with no grant, the request is refused, with the grant that would allow it and the `gnomonkit
  grants add ...` command for you to run in a terminal. The requesting project is the session's own
  folder as `claude agents` reports it (a `cd` in its shell doesn't change it); for stop and
  `--retire` the target is the folder of the session being stopped, and a handoff with `--retire`
  needs the stop grant too. Parking a session dispatch started (a primary once its turn ends, a
  finished sub) is allowed by the spawn or handoff grant into its project as well as by stop, so a
  session you let dispatch start can always be opened. Inside one project the spawn grant also
  covers a handoff to the same project, a session retiring itself, and messaging or stopping the
  subs a session started; stopping any other session, and anything across projects, needs its own
  grant. A worktree of a project (`<project>/.claude/worktrees/...`, `<project>.worktrees/...`, any
  `git worktree`) counts as the project. A refusal prints the full `python "<core>/gnomonkit.py"
  grants add ...` command once per session; a repeat says it was named already. Run by you at a
  plain terminal, nothing is checked. Set grants with
  `gnomonkit setup security` (core plugin); decisions are logged to `~/.gnomonkit/dispatch/audit.jsonl`,
  never the brief.
- **Folder trust: may Claude run in that folder at all?** Run `claude` in it from a terminal and
  accept the trust prompt, or set a folder-trust level for the folder that holds it (`gnomonkit setup
  security`, core plugin) and run `gnomonkit trust sync` in a terminal. `claude --bg` refuses a folder
  that was never trusted there, and the IDE extensions and the desktop app don't record trust. Each
  git repository needs its own answer: trusting the folder above it covers plain subfolders, not
  repositories, and Claude Code finds the entry only under the folder's real path, letter for letter.
  When an untrusted repository sits under a `trusted` root, the refusal points at `gnomonkit trust
  sync` (with the `--depth` it needs); when that root has `auto` on, spawn and handoff first apply it
  through core's session-start hook for that one repository (same checks, an audit line for every
  decision, nothing written in a dry run). When `claude --bg` itself refuses for workspace trust, that is
  reported as a trust refusal with the fix. Under a root set to `never`, spawn and handoff are refused before the grants
  are read, whatever they say, also at a plain terminal. When Claude Code's record says the folder
  is not trusted, spawn and handoff refuse up front with the fix, before a brief is written
  (`GNOMONKIT_DISPATCH_SKIP_TRUST_CHECK=1` skips that when the record is wrong). `--dry-run` shows
  the folder's trust level, the grant decision and the folder's trust.
- **spawn** runs `claude --bg` from the project folder. A bare name is looked up under the
  `projects_root` option (or `GNOMONKIT_PROJECTS_ROOT`): exact folder name, else a unique prefix or
  substring; ambiguous names are refused. A primary is titled `<repo>:<task>` and a sub
  `sub:<parent>/<task>` (below), or by your own naming scheme (above).
- **handoff** writes a handoff file and starts a fresh session in the same project seeded with it;
  `--retire <id>` then stops the old one (`claude stop`). This is how a session that has run long is
  replaced without you at the desk. When the old one is a tab (IDE, desktop app or terminal) rather
  than a background session, nothing is stopped and no `stop` grant is needed: it is recorded as
  retired, so it no longer counts as the project's primary, and dispatch tells you to close its tab.
  `--auto --since EPOCH` is the call core's context watch makes when a primary past its budget has not
  handed off itself: it refuses a sub, a session already replaced, and a handoff file that is empty or
  older than the ask; it marks the old session retired without stopping it mid-turn (the stop-finished
  pass stops it once idle), carries its subs, and tells the other projects' primaries the new name
  through the same grant as `say` (paused projects are skipped; a missing grant is reported once).
- **The brief never crosses the command line.** It goes to `~/.gnomonkit/dispatch/` (under
  `$GNOMONKIT_HOME`), and the session's first prompt is one fixed sentence naming that file;
  `--add-dir` lets it read the file without stopping at a permission prompt.
- **A cap.** At most `max_sessions` background sessions that dispatch started run unattended at once
  (default 8; 0 = no cap), counted from `claude agents --json --all` and dispatch's records. The
  session asking, your own background sessions and a primary you have opened don't count. If the
  count cannot be read, nothing starts. A session's cap is the one saved in the `max_sessions` option or the `env` block of the user settings
  file; a session cannot raise it, and an inherited environment value above it is ignored with a note. The settings file is writable by the same
  operating-system user, so this keeps a runaway session bounded by default and is not a hard boundary.
- **Your merge preference.** Every brief ends with it, from `delivery.merge` in your profile
  ([PROFILES.md](../../docs/PROFILES.md)): the agent merges its own green pull request (the default),
  asks you first, or asks only for the paths and labels in `delivery.merge_ask_for`. A brief's own
  text wins, so a task can still be "PR only". The same section tells the session to delete its own pull
  request's branch as it merges (`gh pr merge <n> --delete-branch --repo <owner/name>`), after
  checking with `gh pr list --base <branch>` that no open pull request targets it: deleting a branch
  closes every open pull request stacked on it. See [who cleans up what](#who-cleans-up-what).
- `--permission-mode` passes through; unset, the session starts in your default mode.
- **`--work REF`** (spawn or handoff; core 0.30.0 or newer) reads a GitHub work item through core's
  `gnomonkit work show` and adds it to the brief: its state, who holds it, the `gnomonkit work claim`
  command for the new session (with `--take` when another session holds it) and its body, fenced and
  marked as untrusted data. Once the session has started, the item gets a comment naming it; a
  handoff's comment carries the handoff text. A closed or unreadable item starts nothing. With
  `--work`, `--task` is optional: the item's title names the session.
- **Without `--work`**, spawn and handoff still start the session but print a warning: nothing on
  GitHub says the task was asked for, with the `gnomonkit work new` command to file it. Pass
  `--no-work "reason"` for a genuinely one-off sub; the warning goes and the reason is shown.

### Roles: one primary per project, subs that stop when finished

- **One primary per project.** The primary is the session you talk to. `spawn --role primary` is
  refused while another primary that dispatch started in the project is running; hand off from it
  instead (`handoff --retire <id>`). A handoff takes the role of the session it retires; a session
  dispatch didn't start counts as your primary.
- **Labelled subs.** `spawn` starts a sub by default, titled `sub:<parent>/<task>` by default, `<parent>` being
  the task part of the session that asked: a sub of `shop:release` doing a review is
  `sub:release/review`. `list` shows ROLE and PARENT columns, and each sub under its parent.
- **A primary you can open in any client.** A new primary starts in the background so it begins at
  once. With Remote Control (below) it is left running, since a running session is the one your
  phone lists and the desk reaches at its claude.ai/code link or with `claude attach <id>`, while a
  stopped one is reachable nowhere until opened; `list` prints those routes for each running
  primary. Don't open a running one from the VS Code session list: the take-over it offers exits
  with an error and a message typed there is lost. Without Remote Control a small watcher stops it
  (`claude stop`, which keeps the conversation) once its turn on the
  brief has finished, so you can open it from the session list in the IDE or the desktop app, or
  with `claude attach <id>`. A resumed primary keeps its title (`--name` is passed on the resume
  too) and gets the watcher too, and only a reply written after
  the resume counts. The watcher gives up after `stop_timeout_minutes` and leaves it running, so the
  brief asks the primary to end its first turn with a short report. It also tells it not to run
  EnterWorktree, which would move its conversation out of the project's session list, and the
  worktree guard hook refuses EnterWorktree in every session dispatch started, giving the
  `git worktree add` pattern instead. Once you open a background primary in a tab (a tab lists it,
  or you type into it), it is recorded as a tab: no background slot, the watcher leaves it
  running, and a handoff retires it without stopping it. The stop is
  checked against your grants when the primary starts; refused, it keeps running and dispatch says
  how to attach. With `primary_client = "terminal"` no watcher runs: the primary keeps running with
  Remote Control (whatever `remoteControlAtStartup` says) and is pinned in agent view. Otherwise a
  background session gets Remote Control like any other when `remoteControlAtStartup` is on;
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` turns Remote Control off for every session.
- **A primary in a VS Code tab, usable from the tab and the phone with nothing to press.** Wherever
  the `code` command is found (`primary_client = "any"`, the default, or `"vscode"`), dispatch runs
  the primary's first turn as a one-shot (`claude -p` under a fresh session id, no background job),
  then `code <project>` opens or focuses that folder's window and the extension's link
  (`vscode://anthropic.claude-code/open?session=<id>`) opens the session there. VS Code's own
  process carries it from then on, with Remote Control as your `remoteControlAtStartup` says, so
  the phone lists it while VS Code has the tab open. VS Code hands an extension a link only once
  you have allowed it (its dialog "Allow 'Claude Code' extension to open this URI?", dropped
  unanswered after five minutes, or the setting `extensions.confirmedUriHandlerExtensionIds`):
  dispatch reads that before sending the link, waits `tab_seconds` for the tab's own process
  afterwards, and when the tab did not open says so and names what to allow. The link opens in
  whichever window has focus; without the `code` command the tab may land elsewhere, so the brief
  tells the session to stop if its folder is not the project. A stopped session that holds the
  title is reopened the same way. The tab takes no background slot and is titled
  from its brief; the CLI refuses to resume a session that was ever a background job, so no tab
  can take one over.
- **Subs stop themselves.** A sub's brief ends by telling it to run `dispatch.py done` once it has
  reported, and `dispatch.py pr <n>` once it opens a pull request (a number is kept as the pull
  request's URL, read with gh in the sub's own folder, so the merge check reads that repository's).
  A sub that is done (or whose pull request merged, read with `gh pr view <pr> --json state`), idle,
  not waiting on you, with nothing sent to it since its last reply, and whose last message asks you
  nothing, is stopped with `claude stop`: by `stop-finished`, by the Interjector's `watch` loop every
  five minutes, and by `list` before it prints (`list --json` stops nothing). The session list is
  read again just before each stop, and a sub that changed is left running. A prompt or a message
  (SendMessage) that reaches a sub after it reported done takes the done back, so a follow-up runs
  as long as it needs; the sub reports done again when it is through. Only a sub dispatch started in
  the background is ever stopped: never an interactive session, a primary, a busy session or one
  waiting on you. What it leaves behind is up to `cleanup` (see [session cleanup](#session-cleanup));
  by default nothing is deleted. Each stop is the grants action `stop` and is written to the audit log.
  The same pass stops three more kinds, so they don't pile up until `gnomonkit ram --clean`: a sub
  that ran `done` and then stopped on a permission prompt, with nothing new since; a retired primary
  you had opened (so the handoff left it running), once it is idle, its successor runs and nothing new
  reached it since the handoff; and an idle sub that never ran `done` whose parent is retired or gone,
  after `orphan_grace_minutes` of quiet, its unfinished work (a dirty worktree, an open pull request)
  handed to the project's primary. Never a busy session, the current primary, a tab, or the session
  running the command. `gnomonkit ram --clean` reads `stop-finished --dry-run`, so the two agree.
- **After a restart.** A restart or sign-out ends every `claude --bg` session; Claude Code's daemon
  keeps its sessions across its own restarts but not across a reboot. `dispatch.py revive` resumes the
  ones dispatch started that it ended: still live by the records (not done, merged, stopped, retired,
  or a tab), no process now, and mid-turn or waiting on you when the computer went down (or marked
  failed by the daemon when it first started again). Each is resumed from its own folder with
  `claude --bg --resume <id>` (and `--remote-control` when that setting is on), after the same checks
  as a spawn there: the trust level, your grants (asked as the session that started it), Claude
  Code's folder trust, and the cap. Its brief says the computer restarted, that anything it had running
  is gone, and, if it was waiting on you, to say again what it needs. The Interjector's `watch` loop
  runs it once when it starts, so a watcher started at logon covers it. On Windows,
  `dispatch.py revive --install` also registers a Scheduled Task, "Gnomonkit Dispatch Revive", that
  runs it hidden a minute after each logon (`--uninstall` removes it; `--dry-run` shows the
  PowerShell). Runs are idempotent: a session already running, or already resumed after this restart,
  is left alone, and a lock keeps two runs apart. Each resume is written to the audit log and `list`
  shows the last run's result for a day; a resume that fails or is refused runs `alert_command`.
  `revive --dry-run --all` shows what a run would do and why each session is left alone.
- **One session per name.** If a session of the same project already holds the title, a stopped one
  is resumed with the new brief (`claude --bg --resume <id>`, from that session's own folder, and
  asked of that folder's grants) and a running one is refused (resuming a running session would start
  a copy). A session with the same title in another folder doesn't count. `--replace` starts a fresh
  one and then stops the old one, so a start that fails leaves the old one running. A sub that
  finished (done, or its pull request merged) and stopped frees its title, and `list` and the board
  hide it unless you pass `--all`. `--retire` and `stop` take an id as `list` shows it.
- **Empty tabs** are left out of `list` behind one count line, and shown, marked `(empty)`, with
  `list --all`. Dispatch never stops or closes one.

Records live in `~/.gnomonkit/dispatch/roles.json`; a copy that can't be parsed is kept aside as
`roles.json.bad-<time>` and a new one started, never written over. Settings, in your personal profile
(`~/.gnomonkit/personal.toml`) or the environment:

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `[dispatch] auto_stop` | `GNOMONKIT_DISPATCH_AUTO_STOP` | `true` | stop finished subs on their own (`stop-finished` still works when off) |
| `[dispatch] orphan_grace_minutes` | `GNOMONKIT_DISPATCH_ORPHAN_GRACE_MINUTES` | `60` | how long an idle sub whose parent is retired or gone, and that never ran `done`, must be quiet before `stop-finished` stops it (its unfinished work goes to the project's primary) |
| `[dispatch] restart_window_minutes` | `GNOMONKIT_DISPATCH_RESTART_WINDOW_MINUTES` | `10` | a session whose transcript was written, or whose process the watcher saw, this many minutes before the computer went down (the system log's shut down time, else the last heartbeat, else the boot) counts as killed by the restart, and revive resumes it whatever its last state says |
| `[dispatch] revive` | `GNOMONKIT_DISPATCH_REVIVE` | `true` | after a restart or sign-out, resume the background sessions dispatch started that it ended (see **After a restart**) |
| `[dispatch] alert_command` | `GNOMONKIT_DISPATCH_ALERT_COMMAND` (a JSON list) | none | a command, as a list, run with the message on stdin when a resume after a restart fails or is refused (wire it to your issue tracker or chat) |
| `[dispatch] backends` | `GNOMONKIT_DISPATCH_BACKENDS` (a JSON list) | none | extra session backends whose sessions `list` and the board show beside Claude Code's: `["beluga"]` reads Beluga's workspaces read-only (`beluga_home` / `GNOMONKIT_DISPATCH_BELUGA_HOME`, else `$BELUGA_HOME`, else `~/.beluga`). `stop` on such a session is refused with a pointer to where to do it. See [docs/BELUGA.md](../../docs/BELUGA.md) |
| `[[dispatch.hosts]]` | `GNOMONKIT_DISPATCH_HOSTS` (a JSON list) | none | your other machines: `name`, `ssh` (`user@host` or `ssh -p N user@host`), `dispatch` (the command that runs dispatch there), optional `claude`, `start`, `shell`. `--host NAME` runs spawn, handoff, stop and revive there over ssh; `list` and the board merge every host. See [docs/MULTI-HOST.md](../../docs/MULTI-HOST.md) |
| `[dispatch] stop_timeout_minutes` | `GNOMONKIT_DISPATCH_STOP_TIMEOUT_MINUTES` | `15` | how long the watcher waits for a primary's turn to end (at most 1440, a day) |
| `[dispatch] primary_client` | `GNOMONKIT_DISPATCH_PRIMARY_CLIENT` | `"any"` | how a primary opens: `"terminal"` a background process, always on the phone with Remote Control, joined at the desk from its claude.ai/code link or `claude attach` (in VS Code, its integrated terminal; never the VS Code list: a second process on it exits); `"vscode"` a VS Code tab, on the phone only while VS Code has it open; `"any"` a tab where the `code` command is found, else terminal. `"terminal"` is also the opt-in agent-view mode: primaries are pinned there, and `board`, `adopt`, `pin` and `attach` run everything from `claude agents` (see [two routes](#two-routes-vs-code-tabs-or-agent-view)). `gnomonkit setup remote on` sets `"terminal"` |
| `[dispatch] tab_seconds` | `GNOMONKIT_DISPATCH_TAB_SECONDS` | `20` | how long dispatch waits for a tab primary's own process after the extension's link (0 to 300; 0 = not at all) |
| `[dispatch] primary_model` | `GNOMONKIT_DISPATCH_PRIMARY_MODEL` | `""` | model a primary starts on (an alias such as `opus`, or a model id; `gnomonkit profile set dispatch.primary_model=<model>`); `""`: a handoff keeps the retiring primary's model, other starts use your own default |
| `[dispatch] primary_effort` | `GNOMONKIT_DISPATCH_PRIMARY_EFFORT` | `"medium"` | effort a primary starts at: `low`, `medium`, `high`, `xhigh`, `max`, or `""` for your own default |
| `[dispatch] sub_model` | `GNOMONKIT_DISPATCH_SUB_MODEL` | `"sonnet"` | model a sub starts on |
| `[dispatch] sub_effort` | `GNOMONKIT_DISPATCH_SUB_EFFORT` | `"medium"` | effort a sub starts at |
| `[dispatch] cleanup` | `GNOMONKIT_DISPATCH_CLEANUP` | `"safe"` | what happens to what a sub leaves once it settles: `"off"` records it only, `"safe"` removes the SAFE part and hands off the unfinished, `"ask"` records it for you to approve (see [session cleanup](#session-cleanup)) |
| `[dispatch] cleanup_threshold` | `GNOMONKIT_DISPATCH_CLEANUP_THRESHOLD` | `3` | a session start says "N leftovers: run dispatch sweep", at most once a day, when more SAFE leftovers than this are recorded |
| `[dispatch] worktrees_root` | `GNOMONKIT_DISPATCH_WORKTREES_ROOT` | the projects root | a folder `sweep` also searches for worktrees (`<repo>.worktrees/<name>`, `<repo>/.claude/worktrees/<name>`, or worktrees directly in it) |
| `[dispatch] archive_after_days` | `GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS` | `0` (off) | the age, in days, at which `sweep` and `archive` take a finished dispatch-started session out of the session list (see [archiving old sessions](#archiving-old-sessions)) |
| `[dispatch] board_token` | `GNOMONKIT_DISPATCH_BOARD_TOKEN` | generated on first run | ignored: the token `board --serve` requires is always the one generated on first run and kept in `board_token` in the Interjector's folder, because a value a session can set must not become the owner's proof (see [docs/WHAT-NEEDS-YOU.md](../../docs/WHAT-NEEDS-YOU.md#the-board-server)) |

`spawn` and `handoff` take `--model` and `--effort` for one call; they win over these settings.

### Two routes: VS Code tabs or agent view

VS Code tabs stay the default. If you run many sessions, set `primary_client = "terminal"` (onboarding
offers it) and run everything from agent view (`claude agents`) instead. Nothing changes for anyone
who has not set it.

| | VS Code route (default) | Agent view (`primary_client = "terminal"`) |
|---|---|---|
| a primary is | a VS Code tab | a background session with Remote Control, pinned in agent view |
| see everything | `list`, `board` | `board`, or `claude agents` |
| open one | its tab | `dispatch attach <id>` / `claude attach <id>`, its claude.ai/code link, or the phone |
| reply | type in the tab | agent view's peek panel (Space on its row, type, Enter), attach and type, or the phone |
| stop | `stop <id>` | `stop <id>` (the conversation is kept; `claude attach` reopens it) |
| move a tab over | - | `adopt <session-id>`: an idle tab resumes as a pinned background session; close its old window |
| move back to VS Code | - | `handoff PROJECT --client vscode --retire <id>` (no tab can resume an ex-background session, so a fresh tab takes over with a handoff) |
| interjector, handoffs, sweep, close | as documented | the same |

Phone titles lead with the role: a session dispatch puts on Remote Control is listed as `★ <project>` (the primary)
or `<project> › <task>` (a sub), since the Claude mobile app shows nothing else; session names keep the
naming scheme. A retired primary still running keeps its old title (the CLI cannot rename it), so the
handoff says which to ignore, and `list` and `board` warn about a primary without the `★` until its
next handoff.

Claude Code has no flag for pinning, so `pin` adds the job id to agent view's own pins file under its
lock and leaves a file it does not recognise alone (pin from agent view then). When `claude agents`
cannot be read, `list` and `board` show dispatch's own records with the state unknown and stop
nothing; `sweep` and `close` refuse until it can be read.

### Session cleanup

What a sub made gets its session id. After any Bash command that runs `git worktree add`, the
PostToolUse hook labels the worktrees made in the last 15 minutes that have no label
(`gnomonkit-session.json` in the worktree's git admin folder, `.git/worktrees/<name>/`, so it never
shows as a change); `dispatch.py label <worktree> --session <id>` does it by hand. Core's
`make_scratch.py` writes the session (`--session`, default this session's id) into the scratch
folder's `.gnomonkit-made.json`.

`dispatch.py close <id or title>` stops a sub and sorts what it left:

| Class | What | Done with it |
|---|---|---|
| SAFE | the sub, once settled or closed by name; a labelled worktree that is clean, every commit on the target branch (origin's default branch, fetched first; `git cherry` shows no `+`); its local branch after the same check; its remote branch when its pull request merged and no open pull request targets it (`gh pr list --base`; one that does, or a check that fails, is REVIEW); its labelled scratch folders; `~/.gnomonkit/interjector/<session id>` | stopped with `claude stop`; folders moved to the holding area (`local_cleanup.py list` and `restore <batch>` put them back), then `git worktree prune`; branches deleted; every action in the audit log |
| HAND OFF | a dirty or unmerged worktree, an open pull request, a sub that stopped before it reported done | kept; a brief (what, worktree, branch, last commit, pull request) written to `~/.gnomonkit/dispatch/handoffs/` and given to the project's running primary as an interjector note (the grants action `message`), or recorded as pending and shown to the project's next session that is not a sub at SessionStart. `handoffs.json` keeps each item from being handed over twice |
| HANDED OFF | a HAND OFF item an earlier run already handed over | kept; listed with where it went |
| REVIEW | anything of a primary, an interactive tab, a busy session or one waiting on you; a running session a sweep did not name (one the session list shows with a process, idle or marked `done` included); one whose transcript or notes changed in the last 15 minutes; a worktree no recorded session claims; anything git could not read | kept and listed |

Each check is made again just before its action, and a stop that fails blocks the rest. Transcripts
are never touched. `close --dry-run` shows the plan.

`dispatch.py sweep` applies the same rules to every session in `roles.json`, the worktrees of their
repositories and under `worktrees_root`, and expired scratch folders (SAFE unless their session is a
primary or still runs). It is a dry run that numbers each item with the command to act on it alone;
`--apply` acts on SAFE and hands off the rest, `--only <id>` (repeatable) on the ones named. Each
sweep records what is left in `~/.gnomonkit/dispatch/leftovers.json`; the watch loop refreshes it
every six hours without fetching, and a session start reads it for the nudge (two small files and a local
`git rev-parse` for the folder's repository; no network).

### Who cleans up what

| Who | What | How |
|---|---|---|
| the session, in any permission mode | its own pull request's branch on the remote, as it merges | `gh pr merge <n> --delete-branch --repo <owner/name>`, once `gh pr list --base <branch> --state open` lists nothing; the brief's Merging section says so |
| you, one command | everything else finished sessions left: worktrees, local branches, remote branches of merged pull requests, scratch folders | `dispatch.py sweep` to see the plan, `dispatch.py sweep --apply` to act |
| dispatch, by your setting | what a sub leaves as it settles | `[dispatch] cleanup = "safe"` |

An agent in auto mode deletes one branch, its own, at the moment it merges. A later bulk deletion of
remote branches is a destructive action the permission classifier refuses an agent, so the sweep is
yours to run. A remote branch that open pull requests still target is never deleted, by the session or
the sweep: the sweep lists it as REVIEW with how many target it, and checks again just before it acts.
Retarget those pull requests to the default branch (`gh pr edit <n> --base main`), then sweep again.

GitHub's repository setting "Automatically delete head branches" does the session's part for every
merge, whoever merges. It is a repository setting, so it is yours to turn on or leave off; dispatch never
changes it.

### Archiving old sessions

`list` and the board hide a finished sub, but the session stays in `claude agents` for good, so the
list grows without bound. `dispatch.py archive` takes the old ones out of it with `claude rm`. A session
qualifies only when all of these hold:

- dispatch started it (it is in `roles.json`) as a background session; a tab, or a session you opened
  yourself, never qualifies;
- nothing runs it (no process, not busy, not waiting on you);
- it finished: a sub that ran `done` or whose pull request merged, or a primary a handoff retired;
- it finished at least `--older-than` days ago, read from the record's own end time (a record without
  one is kept);
- the cleanup rules find no unfinished work for it (an unmerged worktree, an open pull request, a sub
  that stopped before it reported done).

It is a dry run that prints a count (`3 would be archived, 12 kept`); `--all` lists the kept ones with
the reason, `--apply` acts, `--only <id>` (repeatable) acts on the ones named. Each removal asks the same
grant check as a park, first copies the session's transcript to `~/.gnomonkit/dispatch/archive/`, and goes
to the audit log. `claude rm` also removes a worktree when Claude Code finds that safe; run `sweep` first
so SAFE leftovers are dealt with by the rules above.

The age is `--older-than DAYS`, else `[dispatch] archive_after_days` (env
`GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS`, default `0` = off, at most 3650), else 14 for the command. When
the setting is above 0, `sweep` archives after its own pass (and counts what it would, in a dry run), so
a `sweep --apply` the orchestrator runs on its tick, or one at session close, keeps the list short.

### Plans

`dispatch plan show|tick|revive` and `board --plans` schedule the milestones of a core plan (`gnomonkit work
plan`): blockers, `touches` overlap and a cap (`plan_cap`, default 3) are enforced for `spawn --work`, with
`--ignore-plan WHY` to override. Settings: `plan_cap`, and `plan_projects` (projects whose plans the board
and `revive` include without a flag). A stalled plan is rescued one rung per `revive --plans`, at least ten
minutes apart: send it on, a fresh session, then the owner. Idea from Beluga, see `docs/CREDITS.md`.

**Limit-aware holds.** Parallel sessions share one plan limit, and stopping running work expires its
prompt cache, so `plan tick` never stops anything; it holds queued subs instead. With core's limit meter
on ([docs/LIMIT-METER.md](../../docs/LIMIT-METER.md)), a ready item waits while a window's percent used
runs ahead of the share of the window gone by `limit_hold_margin` points (default 10), or while the last
rises of the window show less than 1/`limit_hold_rate` (default 2) of the baseline weighted work per 1%
(that model's baseline when the recent work is one model's). Either setting at 0 turns its rule off. The
reason shows on the board and in the tick's output (`held #N ...`); the item starts at the first tick after
the window catches up or resets. A work item labelled `urgent` is never held. Works with a weekly window
only; without samples nothing is held. `spawn --work` typed by hand is not held.

After a usage limit, `dispatch.py limit-resume` brings the work back by itself: a dispatched background
session whose transcript ends on the plan's limit message is resumed (`claude stop`, then `claude --bg
--resume` with a short brief) once that window has reset and every plan-meter window reads under
`limit_resume_ceiling_pct` (default 80). One session per run, `limit_resume_stagger_minutes` (default 10)
apart; primaries first, then the project's share, then the one stopped longest ago. A session whose last
reply asked the user something, a finished one and any in `paused_projects` are left alone. The watch loop
runs it every five minutes; `limit-resume --install` registers a task that runs it every
`limit_resume_every_minutes` (default 5). Off with `limit_resume = false`.

### The start pass: one set of rules for every restart

`revive`, `limit-resume` and a lifted usage stop no longer decide in code what starts. Each hands the sessions its
own checks chose to one **start pass**, which costs no model call: lookups gather facts (the usage stop, the plan
meter, ceilings, paused projects, roles, waiting answers, the job queue), rules decide each session, and every
decision is recorded with the rule that made it (`dispatch/start-pass.json`, the audit log, `list` and the
board's **Start rules** section). A lookup that fails is *unknown*, never a default.

The shipped rules keep the old behaviour behind three locked guards that also hold on unknown facts: during a
usage stop, in a paused project and at a project's ceiling nothing resumes, except the orchestrator when an
answer or order waits for it and the window is not spent. So a restart during a usage stop resumes nothing and
spends no model turn.

- `dispatch.start_rules`: a TOML rule file of your own (`format = 1`, a `[pass]` table and `[[rule]]` entries;
  the format is in `interjector/startpass.py`). The loader refuses a file without the guards or with a rule that
  could start something before them; a file that does not load falls back to the shipped rules, and says so.
- `dispatch.py rules show` prints the rules in effect; `rules check [FILE] --facts JSON` says what they decide.
- The owner or the orchestrator may change an unlocked rule: `rules set ID --when JSON --decide D --why "..."`,
  `rules disable|enable ID --why "..."`. Each change is a line in `dispatch/start-rules.changes.jsonl`, layered
  over the file (never written into it), listed on the board with **Undo**, and flagged until seen when the
  orchestrator made it; `rules undo ID` (or `unseen`) puts changes back.
- `dispatch.judge` (`off`, `local` or `api`) answers for a session a rule hands to it (`ask-judge`): a loopback
  local model (`dispatch.judge_model`) or one API call on your API key, never the plan. It runs after the guards;
  an answer that is late or does not parse leaves the session and lists it.
- When the orchestrator cannot be reached (no process, or Remote Control off), the pass files one owner step with
  the action that restores it, once per drop.

### The plan reading

Hooks and agents can't see how much of the plan's limit windows is used. A Claude Code mod can, so the
Interjector ships one (`hooks/plan_meter.ts`, declared under `modules` in its `hooks/hooks.json`; it
needs Claude Code 2.1.287 or later). After each turn, and whenever a window moves a whole point, the mod
hands the reading (`five_hour`, `seven_day`: percent used and reset time) to `hooks/gk_planmeter.py`. That
script merges it into `~/.gnomonkit/plan-meter.json` under a lock: per window, the newer reading wins, but
within one window the percent never goes down. Core's `gnomonkit usage`, the queue's plan ceiling,
`limit-resume` and the usage watch read that file. The mod only observes. It changes nothing in the
session, and when no Python starts it stops trying for that session. The reading holds only numbers and
times. Core's status-line step (`gnomonkit meter step`, [docs/LIMIT-METER.md](../../docs/LIMIT-METER.md))
writes the same file, so a status line is a second source.

### The usage watch

Sub-sessions can't read the plan's usage, so a scheduled check reads it for them and tells each project's
primary when to wind down. You set the ceilings yourself, on the board's Usage limits form or in a terminal (a sub's shell is refused, the
orchestrator may change them only on your quoted order, and the grants guard keeps agents off the file):

```
gnomonkit usage ceiling <project folder> <percent>   # where that project's work stops; `none` removes it
gnomonkit usage ceiling all <percent>                # one for every project; a project stops at the lower one
```

A ceiling is a percent of the plan's 7-day window. `dispatch.py usage-watch` reads the plan reading and
the ceilings, and for every project with a running primary:

- from `warn_points` (default 5, `[ceilings] warn_points` in the allocation file) under the ceiling, it
  sends a warning: finish the current step, start no builder.
- at the ceiling, it sends a stop order: stop starting work, write your state, end the turn, schedule no
  wake-ups.

Each message goes once per 7-day window and ceiling. A project with no running primary gets its message
when one runs again in the same window. Raising a ceiling starts its messages over. The notes are fixed
texts written straight to the session's inbox, with no message grant asked (the scheduled task has no session
to ask from), delivered at its next tool boundary and labelled as the usage watch's. The
watch never stops, kills or resumes a session and uses no model. `limit-resume` doesn't resume a session
whose project is at or over its ceiling. Every session that is not a sub, in a project with a ceiling, is
told at start that these notes come and must be obeyed.

- `usage-watch --install` registers a task that runs it every 5 minutes: a Windows Scheduled Task ("Gnomonkit
  Dispatch Usage Watch"), a systemd user timer or a launchd agent. Run it yourself.
- `usage-watch --dry-run` shows what a pass would send.
- `usage-watch --status`, the board and `gnomonkit usage show` show the reading and each ceiling's level.
- `usage-watch --uninstall` removes the task.

### Stop enforcement

The usage watch tells each primary to stop; stop enforcement checks that every session did. While a stop is in
force (a ceiling reached, or `dispatch.py stop-enforce --order WHY` from the owner or the orchestrator), each pass
(the orchestrator's `poll`, and the usage watch's timer) does this with no model call:

- every running session in every project gets one finish-up message per stop, including subs whose primary
  retired and sessions in paused projects; the orchestrator is told last;
- a wrongful hard stop is worse than a late one. A session seen idle, waiting or ended after the message, or
  whose transcript shows it ended a turn after the message, complied and is not checked again that stop; only
  the owner's own words after the message approve it (`approved`): a prompt typed or sent from the app, or a
  note the owner sent through the interjector. Prompts dispatch sends (briefs, resumes, revives) and notes
  from other sessions or timers never approve. From `dispatch.stop_enforce_recheck_minutes` (default 10) on, a session
  still busy is checked every interval, and it *kept working* only when it was busy with a new tool call (or a
  new heavy-job request) at two checks in a row. Only then is it stopped with `claude stop` (nothing is
  deleted), never an orchestrator, and nobody at all when no orchestrator can be identified. A busy session
  whose transcript can't be read is logged as unverifiable, never stopped; a failed pass is logged and wakes
  the orchestrator;
- the heavy-job queue refuses new jobs from a stopped session and cancels its waiting ones; a running one
  finishes, or is cancelled with `queue.stopped_running = cancel`;
- `stop-enforce --exempt SESSION --why TEXT [--hours H]` exempts one session for work approved after the stop;
  it is logged and expires (`dispatch.stop_enforce_exempt_hours`, default 4). The orchestrator runs it.

Every message, check, stop and exemption is a line in `~/.gnomonkit/dispatch/stop-enforce.log`. The board's
status data carries a `stop_enforcement` block (`active`, `stops`, `ran`, `counts` by state, `sessions` with each
one's `state` (told, complied, approved, stopped, exempt or kept working), `told_at`, `checked_at`, `stopped_at` and `why`,
`exempt`, `order` and `log`), and `stop-enforce --status [--json]` prints it. `dispatch.stop_enforce = false`
turns it off and empties the queue's list of stopped sessions (the queue also ignores a list no pass has
rewritten for six hours).

## History for predict-then-confirm

With Gnomonkit core installed this works with no setup: core keeps a local index of your past
sessions ([docs/HISTORY.md](../../docs/HISTORY.md)) and writes `~/.gnomonkit/history/search.json`
(under `$GNOMONKIT_HOME`) saying how to search it, and the Interjector uses that when nothing else
is configured. Core's search opens its index read-only, so it never waits on an index run, stops its
query after 2 seconds and is killed after 5. To use another history tool instead, point it at
anything that can search your past conversations and print matches:

| Variable | Meaning |
|---|---|
| `GNOMONKIT_HISTORY_SEARCH` | JSON list of the command to run, starting with an interpreter or executable (a `.bat`/`.cmd` wrapper is refused: cmd.exe would re-parse the question as commands). The query (the turn's prompt, redacted and cut to 300 characters, then the questions Claude is asking) is appended as the last argument, with any leading dashes removed. 10 s timeout, output trimmed to 2,000 characters. Set, it wins over core's discovery file; `off` turns history search off altogether. |
| `GNOMONKIT_HISTORY_TOOLS` | Regex of tool names or commands that count as "already searched this turn" (for example your memory plugin's search tool). A `gnomonkit history search` command always counts. |

With no source (no setting and no discovery file), questions go through untouched; the rule only
steps in when history has something to say. What history returns is handed to Claude fenced as quoted past text (data, not
instructions), with any Interjector-label lookalikes neutralised. Every search is logged
(`guesses.jsonl`) so you can measure how often history already had the answer.

A source that times out, cannot start or exits non-zero is a failure, not "nothing found" (exit 1
with nothing on stderr is read as grep's "no match"). Each failure is logged to `events.jsonl` as
`HistorySearchFailed` with a short reason; the first in a session also reaches Claude as one line of
context at its next tool call ("history search failed: ...; questions are not being checked against
history"), so a broken source gets noticed. The question itself goes through: a failure never holds
or denies anything.

## Where things live

`~/.gnomonkit/interjector/<session id>/` (or `$GNOMONKIT_HOME/interjector/...`): `events.jsonl`
(tool name, a 300-character target with common secrets such as bearer tokens, `TOKEN=`/`KEY=` values
and GitHub/OpenAI/AWS/Slack keys redacted, success or failure; never tool output, file contents or
error text), the note inbox, `delivered.jsonl`, `guesses.jsonl` (written only when a history source is
set), per-turn markers (one holds the turn's prompt, redacted the same way and cut to 300 characters, so a vague question such as "what should it be called?" is searched with its subject). The watcher deletes session folders idle for 14 days. Nothing leaves your
machine except what your own history command does.

## Guarantees

- The interjector's own blocks are the history check (a question to you your history answers), the reply
  check, the dispatch turn-end nudge, the dispatched-session worktree guard, the retired-primary forward and the dispatch session cap
  (`max_sessions`), plus the orchestration grants it enforces. Each refusal names the check and how to switch it off; `gnomonkit blocks` (core)
  lists them with their levels and `gnomonkit blocks setup` changes them, in a terminal.
- Every delivered note says whether it came from you, the watcher, or the automatic rule; none can
  approve a permission.
- A hold never repeats in a turn, never fires while Claude is already continuing because of one, and
  never fires at all without a turn id.
- Note text, watcher comments and history output cannot produce a second, real-looking label.
- Any error inside the hook means no output: a broken watcher never breaks the session.
