---
name: planning-sessions
description: Activates when the owner asks for a planning session, a review of where the projects are heading, or to be asked what to build next; when a scheduled planning session or a project's daily planning pass comes due; or when the owner says they finished one.
---

> Full trigger text: Activates when the owner asks for a planning session or meeting, wants to talk through the
> projects, be questioned about direction or decide what to build next; when a wake-up or cron set for a
> planning session fires; and when the owner says a planning session (or a recorded meeting) is done.

# Planning sessions: the owner talks, the work items follow

Work drifts when the only direction an agent gets is the brief it started with. A planning session puts the
owner in front of every project in turn: what is in flight, what waits on them, what shipped. It asks two
to five questions per project, and their answers come back as direction changes, new items and items to
stop. The orchestrator prepares it; a page runs it by voice or typing; the orchestrator relays the result.

## Run one

1. **Agenda.** `gnomonkit plan-session agenda --out <scratch>/agenda.json`. Projects come from
   `--project FOLDER` (repeat), else `plan_session.projects`, else the folders with a usage share, in share
   order. Paused projects (`paused_projects`, or `--paused`) come last with one question, or are left out
   (`plan_session.paused_mode`). Read it before publishing: drop a question that makes no sense.
2. **Page.** Publish `meeting.html` from this folder unchanged with the Artifact tool and
   `capabilities: {db: {}, tts: {}, dictation: {}, sample: {}}` (icon `calendar`). Never write the
   agenda into the page.
3. **Seed.** `gnomonkit plan-session seed <scratch>/agenda.json --out-dir <scratch>/seed` prints the writes;
   send them in one Artifact `write_db` batch (`db_op: batch`, `writes` as printed) to the page's `url`.
   Check the page now shows the agenda (one `read_db` list of `agenda`).
4. **Tell the owner it is ready**, with the link, how many projects and roughly how long (about two
   minutes per question). The page is private to them. Voice works in Chrome and the desktop app; on a
   phone or in Safari the page says it is in reading-and-typing mode and works the same way.
5. **Read back** when they say they are done: Artifact `read_db`, `db_op: list`, `collection: answers`,
   saved with `out_dir`. Then `gnomonkit plan-session outcome --answers <that folder> --agenda <agenda.json>`.
6. **Relay.** Give each project's primary its part of the outcome (direction changes quoted verbatim, items
   to stop, new items). File new items with the `gnomonkit work new` lines the outcome prints, after
   checking the ones marked "from words": those were sorted by keywords, not understood. New projects and
   "start now" answers go back to the owner as a numbered list before anything is created.
7. **The week.** For "what goes in this week", show `gnomonkit work roadmap --all` and
   `gnomonkit work week suggest`, and give the owner the `gnomonkit work week pick REF...` line to run
   (or the board page's Pick buttons). You never pick; a pick is their priority, not an order to start.

The page saves every answer as it is given; the owner can pause, skip a project, or mark one "come back
later" and return to it from the agenda rail. A page they leave half done is read back the same way:
unanswered projects show as "not reached".

## The daily pass per project (the activity journal)

Besides the owner's meeting, each project's primary plans on its own once a working day, before its first
builder starts and again after the owner redirects the project. It is a list, not a document: under ten
minutes.

1. `gnomonkit journal plan` prints the inputs: the project's open goals, its running tasks, what the last
   day left as next, its usage share, and this week's estimated against actual time and plan usage.
2. Order the day's tasks from the open goals and the owner's priorities, each with an estimate (time and
   small, medium or large usage). Keep the week inside the project's share: when the estimates of the list
   would pass it, drop or defer from the bottom and say so.
3. Record it: `gnomonkit journal plan --item "1. <task> (<estimate>)" --item "2. ..." --text "<what the order
   rests on>"`. Then start the first task with `journal start`.

The tick keeps the schedule (`journal.planning_every_hours`, default 24): a project is due when its last
planning record is older than that, and its running primary gets one message. After the owner's meeting,
record each project's outcome as its planning pass the same way, so the journal holds the priorities.

## Scheduling

"Schedule a session" means: set a wake-up or cron on your side for the time asked, prepare the page then
(steps 1 to 3, so the facts are fresh), and tell the owner it is ready. If the owner keeps a calendar you
can reach with your own connector tools, you may also add an event at that time with the page link in it.

## A recorded meeting instead

If the owner held the session as a call in a meeting tool, read its transcript or notes from their drive
with your connector tools once the notes have finished generating (an early export can be empty or
partial; check the length before using it). Save it as text and run
`gnomonkit plan-session outcome --transcript <file> --agenda <agenda.json> --speaker "<their name as the
transcript writes it>"`. Lines it cannot tie to a project are listed as unplaced: ask the owner about
those rather than guessing.

## Settings

`plan_session.max_questions` (5), `plan_session.followups` (1 follow-up per question; 0 turns them off),
`plan_session.voice` (`buttery`), `plan_session.speak` (on), `plan_session.paused_mode` (`last`),
`plan_session.since_days` (14, first session only), `plan_session.speakers`. See docs/PROFILES.md.
