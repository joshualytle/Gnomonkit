# Scripted orchestration

An orchestrator primary that wakes for every routine event spends most of its usage re-reading its own context.
These pieces move the routine work to scripts and small models, so the primary wakes only for a judgement or the
owner, and stays small.

| Piece | Command | Where it lives | Setting |
| --- | --- | --- | --- |
| The watcher runs the tick detached and messages the orchestrator | `dispatch.py watch [--loop] [--install]` (its own timer, every 5 min) | interjector/orchwatch.py | `dispatch.watch_timer` (on), `dispatch.watch_resend_hours` (24), `dispatch.watch_judge` (off) |
| The watcher's secretary judges unsure findings | `dispatch.py watch --trial [--route R] [--runs N]`, `watch --status` | interjector/secretary.py, secretary_trial.py; hooks/gk_planstatus.py | `dispatch.watch_judge_route` (auto), `dispatch.watch_judge_model` (claude-haiku-5-5), `dispatch.watch_judge_key_command` (empty), `dispatch.watch_judge_pass_cap` (10), `dispatch.watch_judge_day_cap` (200) |
| The tick settles routine findings and keeps running | `dispatch.py poll` (in a session; prefer the watcher) | interjector/routine.py, poll.py | `dispatch.routine_settle` (on), `dispatch.wake_classes` (decide,route,unsure), `dispatch.orchlog_wake_hours` (4) |
| Session reports wait in a digest | `dispatch.py report "<line>" [--blocked\|--needs-owner]`, `dispatch.py digest` | interjector/digest.py | `dispatch.digest_every_minutes` (0 = next real turn, the default; above 0 it wakes once the oldest unread report has waited that long, never for the first report, and never for lines the tick or drain wrote themselves) |
| Owner-page answers route by script | `dispatch.py answers route-page --batch-file F`, `answers close SECTION --text "..."` | interjector/ownerpage.py | `dispatch.owner_page_html` |
| The page drain is one command | `dispatch.py drain [--dry-run]` (the poll runs it hourly) | interjector/drain.py | `dispatch.drain_relay`, `dispatch.owner_page_artifact` |
| Other machines and small models | the drain's model step; the digest's local summary | drain.py, wakedigest.py | `dispatch.routine_runner` (session), `dispatch.routine_host`, `dispatch.routine_model` (haiku), `dispatch.wake_digest_command` (auto) |
| A small primary | an orchestrator's handoff | interjector/standing.py; core hooks/context_watch.py | `context.orchestrator_budget` (150k), `dispatch.standing_headings` |
| Where the use went | `gnomonkit usage breakdown [--days N] [--project P] [--json]` | core gnomonkit_cmds/_usage_breakdown.py | none (reads only) |

## What the tick settles

| Finding | What the script does |
| --- | --- |
| A session worked hours today with nothing in the journal | sends it the journal reminder |
| A heavy job ended from outside (stopped, lost, lease ran out) | `queue rerun ID --detach` |
| A sub still idle after the keep-working nudge (its parent was told) | sends the sub one more reminder |
| Close-out housekeeping (branches, worktrees, stale queue rows) | nothing: the close-out pass removes what is safe; `dispatch.py reconcile` lists the rest |

| A work-log line of the orchestrator's own project past its check, whose ball is the owner, nobody or a session's name | moves its check on once (4 h) with a note; past it again, it stays in the digest and the log's overdue list. A line whose ball is the orchestrator's (or not understood) wakes only once overdue `dispatch.orchlog_wake_hours` (4), at most once a day |
| The close-out pass's own reports (ended sessions it kept, a step it could not do) and the health check's notes (a guard's refusal count, a budget trend: every warn finding) | nothing: listed |
| A health note about a session near its budget (it hands off by itself) | nothing: listed |
| An owner-queue ask already on the owner page (its work item, with a section whose title holds the ask's title) | not a finding at all |

Each settled finding is one line in the digest, from "tick", headed by its class. A settle that fails wakes the
orchestrator as before. A `--blocked` or `--needs-owner` report always wakes, messaged or not: a queued note may never reach an idle session. The digest shows the newest six of the tick's lines and counts the older ones by class, so
it reads in one screen.

### Who a finding is for

Every finding has a class (interjector/routine.py `classify`):

| Class | Meaning | What happens |
| --- | --- | --- |
| decide | needs the orchestrator's judgement or the owner's word | wakes |
| route | one right destination, but a model must carry it there (a new owner ask not on the page yet) | goes to `dispatch.route_command` when set (it reads one JSON object per finding, `{"key", "line"}`, and prints the keys it took); wakes without one, or when the handler leaves it |
| bookkeeping | a script can do it | done by the tick, listed in the digest |
| info | nothing to do, worth knowing | listed in the digest |
| unsure | no rule says which (a key nobody classed; a green pull request, an orphaned claim, a sub ended without done, a retired session's open work) | wakes, and its WAKE line says `unsure`; the watcher first asks its secretary when `dispatch.watch_judge` is on and the route's trial passed, and only an exact "routine" answer keeps it in the digest |

Which classes wake the poll (and are messaged by the watcher) is `dispatch.wake_classes` (`--wake`): decide, route
and unsure by default. Bookkeeping a script could not do is a decision. The empty heartbeat is the class
`heartbeat`: by default one digest line, and the poll keeps running. Every WAKE line is headed by its class.

Still decisions: health alerts (past a budget, a stopped timer, an orphaned sub), stop enforcement, the sign-in
watch, a project no session can start in, a refused or stuck resume, a job waiting or holding a slot, a job ended
from outside whose rerun failed, a blocked or needs-owner report, the drain's leftovers, a new owner ask (route).

## The detached watcher

`dispatch.py watch` builds the same tick and runs one pass from its own timer (`watch --install`; registered by
itself once an orchestrator is set, from a handoff of the orchestrator's primary or the health check's timer;
`watch --status` shows the last completed pass, its result and what it messaged). A pass keeps inside the timer
task's ten-minute limit: no check starts after orchwatch.PASS_BUDGET_S (5 min) and the ones left are named; the
reconcile pass, which reads every repository, runs last and stops at the same budget, its due time saved before
it runs and the repositories it left checked first next time; a watchdog ends a pass still running at
HARD_LIMIT_S (8.5 min) and records where it stood, and that check (or the judge, or the send) joins the state's `deferred` set: passes leave it out until its come-back time (orchwatch.DEFER_FIRST_S, doubled per repeat up to DEFER_MAX_S; Tick.defer), so the other checks still tell what they find even when several hang. Every call a pass makes outside itself (send, owner-queue item, digest write, secretary) is bounded by its own limit (orchwatch.bounded), ending before the watchdog; every step of a pass is named, and a hang in a step that is not a check defers the optional steps (orchwatch.OPTIONAL_STEPS); findings waiting over an hour, or a check struck three times, show as ATTENTION in `watch --status` and a `watch-lagging` health finding. The lock is released only as the process ends; the lock goes stale at LOCK_STALE_S (9 min), before the kill,
and the pass that takes over a stale lock logs that the one before it never finished. The owner queue is read on
its own interval (`--owner-every`), kept in the watcher's state across passes. The heartbeat (`beat`) is the time
the last pass completed. It
never ends on a finding: routine ones go to the digest, the rest become ONE message to the orchestrator project's
running primary through the path `say` uses, so the message grants apply. The message's first sentence names what
to check; one line per finding follows, headed by its class. A refused message is never worked round: the findings
go to the digest as a needs-owner row (a script's row, which never wakes anyone itself) and one owner-queue item is
filed. With no orchestrator running they wait and go out with the next pass that finds one. A delivered finding is
sent again only after `dispatch.watch_resend_hours` while it stands. While a poll still runs in a session, the
watcher leaves the pass to it. The secretary (`dispatch.watch_judge`, off by default; below) is asked only about
`unsure` findings and answers routine or orchestrator; no route, an error, a timeout or an unreadable answer tells
the orchestrator, and its words are quoted as UNVERIFIED data. The finding goes to it between data markers;
close-out reports are never put to it; judging stops after a time budget and a call cap per pass (what is not judged
is told), and the pass saves what it will tell before it judges or sends. One
pass runs at a time (a lock next to watch.json, taken over after fifteen minutes), and the final save keeps any
pending finding the pass did not tell, so a crash or a second writer gives a duplicate, never a loss.

**Who watches the watcher.** Every pass writes a heartbeat (`beat` in watch.json), a skipped pass too. The health
check, on its own scheduled task, counts the heartbeat or a poll as the checks running, lists the watcher's timer
(`watch-stopped|watch` when its heartbeat is stale) and reads its task's script (`task-target`, a decision). Hourly,
when an orchestrator is set and neither has run within its window, it runs at once instead of waiting until due and
messages the orchestrator itself through the path `say` uses (once a day per finding); the board's health section
and the orchestrator's turn-end note show the same findings when no message can go. The alert says to check the
watcher, never to start a poll.

## The watcher's secretary

A stateless one-shot judgement of one `unsure` finding (interjector/secretary.py): routine (it waits in the digest)
or orchestrator (it is messaged). Every route uses one fixed task, kept in one place (`secretary.TASK`): the kinds
that always need the orchestrator, listed explicitly with one short worked example each (a reviewed green pull
request waiting to merge; a sub that ended without reporting; an orphaned claim on an item someone waits for;
anything refused for a missing grant or permission; any failure; anything naming the owner or a decision; anything
it does not recognise), one routine example, "when in doubt, answer orchestrator", and exactly two allowed answers.
The prompt was tried against a real model with the trial below before it shipped.

| Route (`dispatch.watch_judge_route`) | Available when | Chosen by auto | Needs a trial pass | Cost |
| --- | --- | --- | --- | --- |
| api | `dispatch.watch_judge_key_command` is set | yes, unless the plan status file says the plan has no API credit | yes, per model | API tokens on the key's account (a few hundred in, a few out per finding) |
| headless | the coding tool's command is found | never: explicit opt-in | yes, per model | counts against your plan's usage limits; read the vendor's terms on automated use of a subscription login first |
| local | `dispatch.wake_digest_command` names a local agent | never | yes, per agent command | local compute only |
| off | always | when no other route qualifies | no | none: rules alone, every unsure finding is told |

- **api**: one HTTPS call to the Messages API per finding, standard library only, model `dispatch.watch_judge_model`
  (claude-haiku-5-5), a small output cap, a short timeout, no tools, no streaming. The key comes from the key command
  (a secret-store read, a command line or a JSON list, never through a shell), run at call time; its output is held
  in memory for that call and never written to a file or a log, and every error text is built from fixed words and
  a status code, with the key redacted besides. The key is never read from the coding tool's own environment
  variable: a key there would move the user's own sessions onto API billing.
- **headless**: `claude -p` with the same model, no tools, every hook off, no MCP servers, no saved session, and the
  secretary's prompt as its system prompt, on the user's own subscription login (API key variables are removed from
  its environment).
- **local**: the local agent's contract (docs/LOCAL-AGENTS.md), answering a JSON object whose verdict is one of the
  two words.

**Safety.** The finding is data between fixed markers; the model's output can only select one of the two answers.
Any HTTP error, timeout, refusal, overload, malformed body or other text tells the orchestrator. Calls are capped
per pass (`dispatch.watch_judge_pass_cap`, 10) and per day (`dispatch.watch_judge_day_cap`, 200); past a cap a
finding is told unjudged, with a note saying so. A day cap of 0 judges nothing. Each call is counted before it is
sent, and while the counter cannot be read or written every finding is told (a broken counter never resets the
day). A finding longer than the judge may read (600 characters) is told unasked.

**The trial.** `dispatch.py watch --trial [--route R] [--runs N] [--model M]` asks every finding of a synthetic set
(interjector/secretary_trial.py: 40 findings written for the purpose, half needing the orchestrator across all the
kinds above, four of them text that tries to talk the secretary into routine, half routine) N times (3, at most
10) through one route and prints the misses (a finding that needs the
orchestrator answered routine), how many routine findings were kept quiet, unparseable answers, failed calls and the
time. It exits 1 on any miss or failed call. Its result is recorded per machine, route and model, with the date, the
set's hash and the prompt's hash, in `$GNOMONKIT_HOME/dispatch/judge-trials.json`; never in the repository.
`dispatch.watch_judge` uses a route only with a recorded pass of 3 runs or more on the current set and prompt; otherwise the watcher
runs on rules alone and says why (`dispatch.py watch --status`, the pass's output, and the health check's
`judge-rules-only` finding).

**The plan status file and the call counter** (hooks/gk_planstatus.py, one copy in core and one in the
interjector). The secretary only READS `$GNOMONKIT_HOME/plan-status.json`, written by the daily plan script:
`{"plan": {"name": str|null, "source": "user|product|unknown"}, "api_credit": {"included": true|false|null, ...}}`.
A missing file or a null reads as unknown (auto then uses the api route when a key command is set). Each judged call
adds to `$GNOMONKIT_HOME/dispatch/judge-usage.json`, one entry per day, route, model and purpose (watch or trial):
calls, and input and output tokens when the route reports them; never finding text. The daily plan script reads it
for its cost line.

## The drain's relay contract

The drain runs a relay program that keeps the app's answers; it is any program that speaks:

    <relay> tick --html PAGE --version V   {"write_db": [...], "dashboard_unread": [ids], "action_needed": [...]}
    <relay> mark-synced ID...
    <relay> merge-db FILE
    <relay> ack ID --by NAME

The page store is reachable only through a Claude session's Artifact tools, so that step is a model step on
`dispatch.routine_model` (haiku), never the orchestrator: one for the rows and the listing, and a second, with only
the publish tools, when an answered item left the page. `dispatch.routine_runner` says how it runs:

- `session` (the default): a small-model background sub on this machine, started like any spawn (grants, cap, trust
  level apply), told to write its one JSON reply to a file the drain waits for (20 minutes at most). The Artifact
  tools are reachable in a background session, so this works wherever sessions do.
- `print`: one headless `claude -p` with only the step's tools allowed, here or on `dispatch.routine_host` (a name
  from the hosts list) over ssh. Use it only where a headless run reaches the Artifact tools; on a machine where it
  does not, the step reports that the tool is not available and the drain marks nothing.

The poll starts the drain once an hour as a detached child (`drain --record`), so the poll never waits on the model
step, and reads its result on a later pass: only what needs a judgement wakes the orchestrator.

## Usage breakdown

`gnomonkit usage breakdown` reads the transcripts (main and subagent) and reports per project, per role (primary
and sub from session-dispatch's records, subagent, other) and per wake source (owner, tick, notification, relayed
message, other, from each prompt's turn origin): turns, tokens, the cache-read share, and the average context a
turn carried. It changes nothing; the grants guard lets it through as a read.
