# The activity journal

Work items say what is wanted and pull requests say what changed. The journal says what each session did
today, in what order, how long it took against its estimate and what it cost in plan usage, so you can read
each project's day like a person's notes, compare days, and redirect a project from what you read.

## What a session writes

Every command works on the project of the current folder (a worktree writes to its project); `--project`
names another.

| Command | When |
|---|---|
| `gnomonkit journal start "<task>" --estimate 45m [--usage small\|medium\|large\|N%] [--ref owner/name#N] [--why "..."]` | before a task: the estimate is made now, never back-filled; it prints the task's id |
| `gnomonkit journal done [TASK] --text "<what changed>" [--left-over "..."] [--pr N]` | when it ends (default: the session's newest running task) |
| `gnomonkit journal note "<text>" [--task TASK]` | anything worth knowing that is not a task |
| `gnomonkit journal goal open "<goal>" [--ref R]`, `goal met <id>\|--ref R` | goals that span tasks and days |
| `gnomonkit journal plan`, then `plan --item "1. ..." --item "2. ..."` | the planning pass: its inputs, then the ordered list |
| `gnomonkit journal summary --accomplished ... --goal ... --waiting ... --next ...` | the end of the day, and before a handoff |

Plain words a person outside the session understands. Nothing secret: text is scrubbed, but do not rely on it.

## What is recorded without the model

- **Actuals.** `done` reads the session's own transcript, and its subagents', between the task's start and
  now: wall minutes, active minutes, API-equivalent dollars, and the plan percent of the 7-day window through
  the limit meter's measured rate (the same pricing as `work cost`, docs/WORK-COST.md). Usage is small under
  0.5%, medium under 2%, else large. The verdict compares minutes: within 15% "right", more "low" (the
  estimate was low), less "high". Without a transcript the actual says usage was not measured.
- **Commits and pull requests.** `done` lists the commits on the branch since the task started (leaving out
  the default branch's own) and the pull requests recorded for the session.
- **Estimates from the ledger.** A task with `--ref` gets the cost ledger's median (`work estimate`) stored
  beside the session's own estimate, once enough items have finished to give one.
- **Session-dispatch** writes a record when it starts a session (`spawn`), a sub records its pull request
  (`pr`), a pull request merges through `merge` (attached to the session's running task), a sub reports
  `done` (every task it left running is closed with its measured actual), and at a `handoff`.
- **`work close`** meets every open goal that names the item.

## Reading it back

| Command | What it shows |
|---|---|
| `gnomonkit journal day [--date D] [--json]` | the day's entries with commits, pull requests, estimate against actual, and the day summary |
| `gnomonkit journal goals` | open goals with their ids |
| `gnomonkit journal feed [--days N] --json` | the feed an app reads (below) |
| `gnomonkit usage show` | per project with a share: this week's estimated against actual time and plan percent, and the estimates of running tasks |

When no session wrote a day summary, the script builds one: the done tasks with their pull requests, the
goals still open, and the next tasks (those still running, then the last planning list).

## What was accomplished

`gnomonkit journal accomplished [--days 7] [--json]` lists the major things completed, newest first, by day
and project, each with its time, one plain sentence and a link. It is built from what is already recorded:
finished tasks and merges in the journal, and the work items core's work summary saw close in the last 14
days. Nothing is written by hand. "Major" is a rule:

1. a finished task or a merge that names a work item (`--ref`);
2. a closed work item, with an owner step (`gk:owner`, an item off your page) marked as yours.

The rest (a task or merge with no work item) is routine and shows as one count per project and day. The
command, the journal tick and every `journal done` write the result to
`$GNOMONKIT_HOME/journal/accomplished.json`. The board shows its last three days as **Done**, the portal's
Work tab shows it under **Accomplished**, and a report page can include the `--json` output as a section.

## Planning

A project's primary plans once a working day before its first builder starts, and again after you redirect
the project: `journal plan` prints the open goals, running tasks, the project's usage share and the week so
far; `journal plan --item ...` records the ordered list. The tick keeps the schedule: a project with a usage
share, or with journal entries in the last seven days, is due when its last planning record is older than
`journal.planning_every_hours` (default 24, 0 turns it off), and its running primary is told once that day.
The planning-sessions skill has the daily pass and the owner's own meeting.

## The feed and your replies

The board server serves the feed at `GET /journal.json?days=N` with the board token (docs/WHAT-NEEDS-YOU.md,
"Journal JSON"). A reply on an entry or on a project's day is `POST /api/journal-reply`: it goes to the
project's primary (a stopped one is resumed; with none, the orchestrator's primary) as an answer in its queue,
with the board's proof, and is acted and confirmed like any answer. The journal records that you replied.

## The tick

`dispatch.py poll` runs `journal tick` every poll: it imports the interim day files, tells due primaries to
plan, and reports, once a day, each running session dispatch started that has worked at least
`journal.silent_hours` (default 3) today and written nothing to its project's journal. Worked means busy: the poll
adds up the time each session is seen busy (at most 15 minutes per poll), so hours since midnight, an idle or
waiting session and a session of a paused project count for nothing.

## Interim day files

Markdown day files kept by hand under the dispatch folder, `journal/<project>/<YYYY-MM-DD>.md`, are imported:
`## HH:MM  <task>  (<work item>)` entries with `- who:`, `- estimate:`, `- why now:`, `- done HH:MM:`,
`- commits / pull requests:`, `- actual:` and `- left over:` lines, a title starting "Planning" with its
numbered list, and a `# Day summary` block. Importing again adds only what is new, such as the done lines of
an entry finished since. `gnomonkit journal import [--dry-run]` runs it by hand.

## Where it lives

`~/.gnomonkit/journal/<project>/<YYYY-MM-DD>.jsonl` (GNOMONKIT_HOME moves it): one JSON record per line,
appended and never rewritten, local to this machine. Settings: `journal.planning_every_hours`,
`journal.silent_hours`. `GNOMONKIT_JOURNAL_NOTE=off` drops the reminder at session start.
