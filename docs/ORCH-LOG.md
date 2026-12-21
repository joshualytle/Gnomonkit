# The orchestrator's work log

A session that orchestrates (a project's primary, above all the one that runs the other projects) owes
something on many threads at once: an ask from the user, a relay it promised, a follow-up, something it noticed
and has not filed yet. Its context is replaced at every handoff and shrunk at every compaction, so none of that
may live only in its memory. The work log is where it writes each thread down.

## The commands

    gnomonkit orch add WHAT [--ball B] [--next TEXT] [--check 2h|HH:MM|ISO] [--link owner/name#N]
    gnomonkit orch list [--all | --overdue] [--md] [--json]
    gnomonkit orch note ID [TEXT] [--ball B] [--next TEXT] [--check WHEN] [--link L]
    gnomonkit orch close ID --proof "what shows it is done"
    gnomonkit orch due [--all-projects] [--json]
    gnomonkit orch import FILE [--apply]

- **One line per thread**: an id (`O-1`, `O-2`, ... per project), when it was opened, what it is, who has the
  ball (me, the user, a session's name, nobody), the next step, when to look again (`--check`), and a link.
- **`--check`** takes `30m`, `2h`, `1d`, a clock time (`08:30`: the next one) or an ISO time. Without it a line
  is due after the `orch.check_hours` setting (24 hours by default). `orch note ID --check ...` moves it on.
- **Closing needs proof**: a merged pull request, a closed work item, a check that passed. A closed line stays
  in the log (`orch list --all`).
- **`orch import`** reads a hand-kept Markdown log: a table with the columns id, opened, what, ball, next,
  check, link and a closed table with id, closed, what, proof (columns matched by name, so `orch list --md`
  reads back in). It is a dry run until `--apply`, and a second run adds nothing already there. A pipe inside
  a cell is written `\|`; a row whose cell count differs from its header's is skipped and counted.
- Every command works on the project of the current folder (a worktree counts as its project) unless
  `--project` names one.

## Who keeps one

A project's primary may; the orchestrating primary should. A sub-session is refused every write (`add`,
`note`, `close`, `import --apply`): it reports to the session that started it, and that session logs the
thread. The primary's brief (spawn and handoff) says so. Any other session may write to any project's log
with `--project`: the orchestrator keeps lines for projects it does not sit in.

## Where it shows up

| Place | What it does with the log |
|---|---|
| The dispatch tick (`dispatch.py poll`) | each open line past its check is a finding once a day until its check is moved on or it is closed; a paused project's lines wake nobody |
| A primary's handoff | the brief gets a "Your work log" section: how many lines are open and overdue, and the command to read them. The lines themselves are never copied, so the brief cannot go stale |
| The turn-end nudge | its reminder to a background primary whose subs still run names the lines past their check; they never hold a turn on their own |
| The primary's brief | tells it to add a line in the same turn a thread starts and close it with proof |

## A log is an index, not a work item

Real work gets a work item (`gnomonkit work`), and the line links to it. The log is the orchestrator's index
over work items and loose threads: the relay it owes, the answer it waits for, the thing it means to file.

## Where it lives

`$GNOMONKIT_HOME/orchlog/<project>.jsonl` (else `~/.gnomonkit/orchlog/`): one JSON record per event (add,
note, close), appended and folded on read. Text is scrubbed of secrets the same way the journal's is.
