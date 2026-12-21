# What needs you

When several sessions run at once, the steps only a person can take (a login, a click in a settings
page, a decision, a command an agent's shell is not allowed to run) used to end up scattered across
replies, handoff notes and issue comments, each worded differently. The **owner queue** is one place
for them, and one place to look.

## How a step gets in

A session that hits a step it cannot take files it:

    python dispatch.py needs-owner --title "Sign in to the registry" \
        --command "registry login --web" --body-file why.md [--repo owner/name]

`dispatch.py` is in the interjector plugin's `session-dispatch` skill. Without the interjector,
`gnomonkit work owner file --title ... --command ...` does the same.

- It makes an issue labelled `gk:owner` in a **private** repository (the project's own, else your
  work repository, else `--repo`). A public repository is always refused, whatever `work.allow_public`
  says: the queue holds what you must do by hand, and that is not for the public.
- Each ask is one comment on the issue: the session that asked, the exact command, and the reason.
  Asking again with the same title (the same step, still open) adds a comment to the same issue, which
  is how the queue knows how many sessions are blocked on it.
- Everything sent is scrubbed of secrets first, as for all work items. Never put a secret in a step.
- The issue is not a work item (no `gk:work` label), so it stays out of the work list and the history
  index.

## Where you see it

| Route | What to do |
|---|---|
| Terminal, or VS Code's integrated terminal | `python dispatch.py list` prints the sessions, then **Needs you**: each step with how many sessions are blocked on it (the most-blocked first), who asked, and the command to run. `python dispatch.py needs-owner list` prints only the queue. |
| A page in a browser or on a phone | `python dispatch.py board --html [PATH]` writes one self-contained page: the steps with their exact commands at the top, then each session and its state, then the open work items per repository. `--watch 30` rewrites it every 30 seconds and the page reloads itself, so a tab stays current. No script and nothing from the network is on the page. |
| Another app | `python dispatch.py board --json` (or `needs-owner list --json`) prints the same data; its keys are below. |

`board --json` and the server's `/board.json` carry:

| Key | What it holds |
|---|---|
| `generated` | When the board was read (seconds since the epoch) |
| `error` | Why the session list could not be read, or null |
| `counts`, `hidden` | Sessions per state; empty tabs and archived subs left out |
| `sessions` | Each session, its state, git facts, role and `owner_items` (the steps it is blocked on) |
| `hosts` | Sessions on other machines, per host |
| `owner_queue` | The steps only you can take, the most-blocked first |
| `open_work` | Open work items of the sessions' repositories |
| `usage` | The usage watch's one line (plan use against your ceilings), or null |
| `agent_jobs` | What the agent jobs last reported (spend, cap, each job's last run); absent when none |
| `roadmap` | Core's `work roadmap --all --json`, or null when it cannot be read (docs/ROADMAP.md, "JSON contract") |
| `week` | Core's `work week --json`: your picks priced against the plan, or null (docs/ROADMAP.md) |
| `loading`, `queue_error` | Server only: the queue's first read has not landed yet; the last refresh failed |

The page shows the week (picks, a bar of the estimate against what is left, the verdict, per-product
subtotals) and a roadmap per product (milestones as timeline rows with their items folded underneath),
and the plain text board prints one `Week:` line. `GNOMONKIT_OWNER_QUEUE=off` skips these reads too.

Which repositories are read: the origin repository of every session's folder, plus the one a bare
`gnomonkit work owner list` picks in the folder you run it from. A repository that cannot be read
(offline, `gh` not logged in, public) is skipped without an error. `GNOMONKIT_OWNER_QUEUE=off` skips
the lookup altogether.

In VS Code, run the commands in the integrated terminal, or add them as tasks with
`gnomonkit vscode tasks --write`. For the board, open the written file from the Explorer with
**Open Preview** or in the browser; on a phone, serve or sync the file however you already do for other
pages and use `--watch`.

## Taking a step

Do the step, then clear it:

    python dispatch.py needs-owner done owner/name#12 --note "signed in"

Closing the issue on GitHub does the same. A cleared step can be asked for again later: the next ask
opens a new issue.

## For sessions

The `work-items` skill and a dispatched sub's brief tell sessions to file a step like this instead of
writing an "owner steps" list into a reply. The interjector's reply check holds a report-shaped reply
that has such a list once, and points at `needs-owner`. File the step, then name the item in one line.

When filing, say where the step can be done: `--where phone` (a tap, a link to open, a question to answer) or
`--where pc` (a command, a script, a file on a drive). Never file a command or a script as `phone`; without
`--where` the queue decides from the step (see [Where a step can be done](#where-a-step-can-be-done)).

## Answers

You answer a needs-you item on the board (the **Answer** form on its card). The answer reaches the session
blocked on it as a **queue**, not as text pasted into a prompt:

1. Each session has one queue file, `dispatch/answers/<session>.json` in the Gnomonkit home. A record holds
   `id`, `item`, `answer`, `at`, `urgency` (`normal`, `soon`, `urgent`), `after` (an answer that must be
   acted first), and its state.
2. The session gets one short note (or, if it is stopped, the same note when it starts) naming the file. It
   works the queue one answer at a time with the `answer-queue` skill: `dispatch.py answers next` takes the
   next, the session acts, then `dispatch.py answers ack <id> --acted "<one line>"`. A hook reminds it while
   answers are open.
3. Each answer moves `queued` -> `delivered` -> `acted` -> `confirmed` (you confirm on the board). The item
   leaves your list only when its newest **proven** answer is `acted` or `confirmed`.

**Trust.** An answer is your own input only when it carries a proof the board made: an HMAC over the record,
keyed with the board token already described below (no second secret), bound to the session it is for. The
board's child process makes it; a session, a peer message, a file a session can write or an environment
variable cannot. An edited answer, one moved to another session or one made without the board shows as
**UNPROVEN**: it may be read as a labelled note, but never as your approval, and it never clears an item.
A proven answer answers the question it names, nothing wider: it is no grant, changes no permission setting
and approves no permission prompt of the tool itself. Answers from an app that predates this board arrive
unproven and stay so. A broken queue file, a bad proof, an unknown state or a missing key refuses and says
why; the route is the board, the orchestrator, or `needs-owner`.

What the design rests on, and what it does not. **The signature carries the trust, not the folder guard.** The
grants guard resolves a command's path words the way a shell does before it matches them: `.` and `..`, `~`
and `$HOME`, braces, globs matched part by part (in any folder name), a relative word joined to a `cd` (a glob
`cd` too), and short names. A write, move, delete, copy or extract that names the answers folder, the board
token, the session records or a folder that holds them (`mv ~/.gnomonkit/dispatch ...`) is refused, and so is
a writing or deleting command that names the Gnomonkit home with a variable it cannot resolve. It cannot stop
a path an interpreter builds at run time (`python -c` with the path joined from pieces, a script written earlier),
because the guard reads the command's words, not what a program does. So the queue is built so a direct
write gains nothing: a record is valid only in the queue it was routed to (the proof covers the session);
an unrouted record in a session's queue is refused; a state change to acted or confirmed carries a second
mark only the answer commands can make, and an edited one counts as no answer; an acted answer is also
written to a signed ledger (`used.json`), so putting a record back to queued does not replay it; a queue
holding one id twice is refused. A note from a session (no proof) can be queued only into that session's
own queue, always under a new `n...` id and with no `after`, is printed framed line by line so its text
cannot pass for a record, and is counted separately from your answers by the start hook. Residuals: a
same-user program that reads the token file, or moves the Gnomonkit home, can forge a proof, as it can for
every board-token action; deleting a queue file or the ledger can only make a genuine answer show again to
the session it was for, never create one. Rotating the board token turns every pending answer UNPROVEN
(they were signed with the old key); ask again on the board. Not covered by this feature's review: where
a board token set by a setting comes from, whether the caller kind "owner" can be claimed by a session,
`relay.send`, the spawn grants of an ingestion session, and who may read another session's queue with
`answers list --session`.

**Routing.** `answers route` moves an unrouted answer only to a session that asked the item (the owner
queue lists it among the item's sessions); otherwise it refuses and says why, and it refuses when the
owner queue cannot confirm the ask.

**Big batches.** When you send many answers at once, a rule decides whether a session works them out
(an *ingestion* session reads the batch, finds each answer's session and dependencies, and routes them) or
they go straight to their sessions. Settings (profile `[dispatch]` or `GNOMONKIT_DISPATCH_<NAME>`):

| Setting | Default | Meaning |
|---|---|---|
| `answers_ingest_count` | 8 | this many answers or more |
| `answers_ingest_sessions` | 4 | this many sessions touched or more |
| `answers_ingest_unclear` | on | any answer with no clear recipient |
| `answers_ingest_dependent` | on | any answer that depends on another (`after`) |
| `answers_ingest_start` | `over` | `over` starts an ingestion session only over the thresholds, `always`, or `never` |
| `answers_ingest_model` | empty | the model that session runs on |

`dispatch.py answers status [--batch ID]` shows a batch's states; `answers list` a queue.

**Board JSON.** `answers[]` (`id`, `session`, `item`, `state`, `state_at`, `result`, `urgency`, `at`,
`after`, `batch`, `routed_by`, `proven`, `problem`, `chars`; never the text), `answers_errors[]`,
`sessions[].answers` (counts per state), `sessions[].link` (the session's web link when known, else
`null`), `owner_queue[].answer` (the newest answer's state; `unproven` when only unproven notes exist), and
`owner_answered[]` (items cleared by an answer, no longer in `owner_queue`).

## Items each project owns

Since interjector 1.80.64 the owner's items are data that each project's sessions own, not a page one session
edits. An item lives in its project's file, `$GNOMONKIT_HOME/owner-items/<project>.json` (the project's folder
name; a worktree counts as its repository, and a dispatched session as the project it was started for), and only
that project's sessions change it:

    dispatch.py items add <id> --ref owner/name#N --title "..." --group broken|blocks|wanted|optional \
        --rank <n> --why "<why now>" --where phone|pc --option "..." --option "..." --body "..." [--step "..."]
    dispatch.py items update <id> ...          the same question, changed (priority, words, place)
    dispatch.py items rewrite <id> ...         a new question (new answer options): a new id, the old one closed
    dispatch.py items confirm <id> | --all     still right as it stands
    dispatch.py items close <id> --note "..."  acted on, or no longer needed
    dispatch.py items list [--all] [--json]

- **Every item has a work item.** `--ref owner/name#N`, or `--file`, which files one through the owner queue
  (`needs-owner`) and uses its number; an add is refused without one.
- **Priority is the session's.** The group (broken, blocks, wanted, optional), a rank within the project (1 first)
  and one line saying why now. The short list across projects is `dispatch.py page now`: broken first, then by
  group and the sessions' own ranks.
- **One project's items only.** A session changes only its own project's items: the project comes from its
  dispatch record, and a session with no record is refused (only the owner at a terminal goes by the folder they run in). The
  owner may name another project with `--project`. Ids and shown numbers are unique across projects; ids are never
  reused. `--owner` names one of the project's own sessions. `--html` and `--meta` (raw HTML) are the owner's.
- **No edit is lost.** Every change is one read-modify-write of the project's file under a lock file beside it
  (`.<project>.lock`; one a dead writer left is taken over after two minutes), so an answer recorded while a
  session edits the same file survives that edit. Once the owner has answered, the question (title, body, steps,
  options) stays as the owner saw it; priority still moves.
- **Answers go straight to the owning session.** `POST /api/item-answer {id, verdict, note?}` on the board (or
  `dispatch.py items answer <id> --verdict ...` by the owner) records the answer on the item first (held), then
  sends it word for word, with its time and project, to the session the item names, else the session that asked
  for its work item (the whole `owner/name#N`), else the project's running primary, each only one of the item's
  own project's sessions, and marks it routed; no model call. The owner's words are stored and sent exactly as given: an answer over 500 characters or
  a note over 4000 is refused, never cut. The same words again on a routed item, or while another run is delivering
  them, are not sent twice; different words are a new answer. With no session of the project running the
  orchestrator gets it, told to pass it on, and the record says so (`fallback`). Each answer records how it came (`via`: board, terminal, orchestrator, page). The item leaves
  the owner's list once routed and shows as answered until its session closes it. An answer no session takes stays
  on the list, marked; the orchestrator is told and the hourly check delivers it again. Answers given on the
  published owner page (the drain, `answers route-page`, `answers close`) are recorded on the items the same way.
- **The hourly check.** `dispatch.py page check [--dry-run] [--no-refs] [--json]` reads every item's work item in
  one GitHub call. It closes an item only when that read says its work item is done (an issue closed as completed,
  a merged pull request); one closed any other way (not planned, a duplicate, a pull request closed unmerged) is
  flagged to its session instead, and when GitHub cannot be read nothing is closed and the check says so
  (`states_read` false). It delivers held answers again, finds open owner steps on GitHub with no open item, and
  tells each project's running primary which items to confirm, update or close (an item not confirmed for
  `confirm_days`, an answered item not closed), the same reason at most once a day. Past `stale_days` an
  unconfirmed item is shown as possibly out of date, and an item of a project with no running session says so. The
  watcher's pass starts it once an hour while item files exist; it also runs on its own. `done` warns while the
  session's project has items it has not confirmed or answered items it has not closed, or its file cannot be read.
- **A broken file is said, not hidden.** A file that is not valid JSON, holds items that are not objects, or was
  written in a newer format is refused (never read as empty, never rewritten older). `needs_you` still shows every
  other project and names the file in `errors[]`; the check and `items list` exit 1 and name it.
- **Settings.** `dispatch.py page set confirm_days 3`, `stale_days 7`, `focus_title`, `focus_projects` (a comma
  list), kept in `page.json` next to the owner page's saved copy.
- **Moving a hand-made page over.** `dispatch.py page import --map F [--write]` (the owner or the orchestrator,
  once) turns each answerable section into an item of its project. The mapping names projects by item id, by the
  project name a section shows, or by id prefix (`{"ids": {}, "names": {}, "prefixes": {}, "default_owner": ""}`);
  the import refuses while any item has no project, reads each section's work item from its own text, and compares
  the result (ids, titles, answer options, counts per list) with the page, and counts every `<section` on the page
  against those it read. `--items-dir` tries it elsewhere: its settings and export go in a `page` folder inside it
  (or beside `--out`), never over the real ones. It is refused while item files or `page.json` exist unless
  `--force`, which keeps a dated `.bak` of each file it replaces and lists the items, answers and closes it drops,
  and while an id it would write is already another project's. `page` is not a project name: `page.json` is the
  settings file. `page
  render` writes a static export (`needs-you.html` beside the saved page; never over it).

## The board server

    python dispatch.py board --serve [--port N]

serves the page and `/board.json` on **127.0.0.1 only** (default port 8765). Nothing is public: reach it
through your own private tunnel. Every request needs the token, which the server generates on its first run
and keeps in `board_token` next to the board; the command prints the link with it. The token is never taken
from a setting: the `dispatch.board_token` setting and `GNOMONKIT_DISPATCH_BOARD_TOKEN` are ignored, because a
value a session can set must not become the owner's proof, and only the owner, at a terminal, creates the
file. Only the owner is shown the link with the token; rotate it with `POST /api/rotate-token` (the current
token proves the owner), which returns the new link once. A GET takes the
token as `?token=` or in an `X-Board-Token` header; a POST only in the header.

A running server keeps the code of the plugin version it was started from: after an update it is not live
until it is restarted. The server records its process and version in `dispatch/servers/board.json` while it
runs, and the session health check reports `server-outdated` when that version is not the installed one.

`board --serve` therefore runs a small supervisor, not the server itself: the server is its child (`--worker`).
Every few seconds the supervisor compares the child's version with the installed one and, after an update,
restarts the child from the installed folder, so no step is left for anyone; a child that exits is started
again with a growing wait. The child lives in a kill-on-close job object on Windows and in its own process
group elsewhere, so ending the task that started the supervisor ends the server and frees the port. A server an
earlier start left running (recorded in `board.json`) is ended before the new one starts. The server checks every
request against the token file, so a rewritten token needs no restart. A refusal (HTTP 401) names the server's
version (`server_version`) and the route; `board --serve --check` asks the running server for `/board.json`
with the token file's token and, on a 401 from a server older than the installed version, says: the board
server is running an older version; restart it.

The page then has buttons. Per needs-you item: **Done** (`needs-owner done`), **Copy command** and an
**Answer** form (`POST /api/answer`, see Answers); per acted answer **Confirm** (`answer-confirm`). Per
session: **Message** (queued for its next step), **Attach** (shows `claude attach <id>` and the Claude-app
link when the session list gives one), and for a sub **Stop** while it runs or **Archive** once it has
ended. A **New session** form takes project, role, task, work item and host and runs `dispatch spawn`.
Per roadmap item and per pick: **Pick** or **Unpick**, which runs core's `work week pick|unpick REF
--from-board` with the board token in its environment (core refuses `--from-board` without it); the
roadmap and the week are reread on the next page load.
Per failed or stopped heavy-queue job of the last day (**Stopped jobs**): **Run again**, which posts
`POST /api/rerun {"id": N}` (a whole number, or digits as text) and runs core's `queue rerun N --detach`: the
job goes back in line as a new job with the same command, folder, kind and size, so it still waits for the
memory floor, a heavy slot and game mode. A second tap finds the first rerun in line and is refused. The answer comes at once (`{"ok", "exit", "output"}`, the output naming the new job and its log file; `502` with
core's reason when it is refused). Core refuses a job that finished ok, has been run again since, or was
stopped with its session for plan usage (`stop_reason: "usage"` on its queue log entry) while the plan's
7-day reading is still at or over that project's stop line; the page shows the reason instead of the button.
`POST /api/pause {"folder": F, "on": true|false}` (since interjector 1.80.43, core 1.82.36) pauses a project
or takes it off the paused list: it runs core's `paused set F on|off --from-board`, which only the board's proof
(or you at a terminal) may run, saves `dispatch.paused_projects` in the personal profile and logs the change
in the switch log, so `POST /api/switch-undo {"id"}` puts it back. `F` is a folder's name or absolute path, as
`projects[].folder` gives it. `on: true` is accepted only for a folder or name that `projects[]` lists;
anything else answers 400 with `error` "F is not one of the projects in the projects folder, so it was not
paused; pick a project from the list", and nothing is written. `off` stays open to any folder, so a stale
entry can still be taken off; it removes every entry naming that folder. Pausing a project already paused,
or resuming one not listed, changes nothing. When another entry still covers the folder (a parent folder, or
the folder's name), `output` says which: "F stays paused: the entry E covers it, so nothing changed. Resume E
to take it off." (or, when an entry was removed, "resumed F (it stays paused: the entry E covers it)").
Each action runs the same dispatch command as at a terminal in a child process, so grants, caps and
naming apply unchanged, and each is written to the audit log (the action and its arguments, never the
token or a message's text). A value starting with `-` is refused before anything runs.

Without `--serve`, `board --html` writes the page with no script and no buttons.

## Where a step can be done

Every step in the owner queue says where it can be done, so a client can show the phone's list apart from
the computer's: `where` is `phone` (a tap, a link to open, a question to answer) or `pc` (a command, a script,
a file on a drive), and `where_set` is `true` when someone said it (`needs-owner --where phone|pc`; it is kept
as the label `gk:where-phone` or `gk:where-pc` on the issue) and `false` when it was worked out from the step.

The rule when nobody said: a step whose `command` is only web links is `phone`; any other command, a script
path or a path on a drive is `pc`; no command and a plain question is `phone`, unless its words hold a fenced
block or a path (then `pc`); anything unclear is `pc`. A step that needs a computer shown on a phone is worse
than the other way round. An item filed before the field existed is classified by the same rule when it is
read, so nothing has to be rewritten; `dispatch.py needs-owner reclassify` lists the open items that carry no
label (a dry run) and `--apply` writes it once, never over a label somebody set.

It appears wherever the queue does: `needs-owner list --json` (`items[].where`, and `counts` as
`{"phone": N, "pc": N}`), `/board.json` and `board --json` (`owner_queue[].where`; the board server's cached
copy is a copy of the rows, so the field survives it), and `dispatch.py list` and `needs-owner list` in text,
grouped "on the phone (N)" then "at the computer (N)", the phone first, with both counts in the summary line.

Decisions carry `phone_answerable` instead (always true, see docs/DECISIONS.md): a client treats a decision as
`where` = `phone`, and a row with neither field as `pc`. `ownerq.where_of(item)` is that one rule.

## The JSON shape

`board --json` (also with `--html`) prints, and `/board.json` serves, one object. An external app may
rely on these keys; new keys may be added, none is renamed or removed without a major version.

| Key | Meaning |
|---|---|
| `generated` | seconds since 1970 when it was read |
| `needs_you` | since interjector 1.80.64: the owner's items from every project's item file (see "Items each project owns"), `null` when no project has one: `v` (1), `generated_at`, `counts` (`total`, `by_group` {`broken`, `blocks`, `wanted`, `optional`}, `by_where` {`phone`, `pc`}, `answered`, `held`), `items[]` (waiting on the owner, in priority order: `id`, `number`, `title`, `project`, `ref`, `ref_url`, `group`, `rank`, `why`, `where`, `focus`, `options[]`, `steps[]`, `body_html` (written by sessions or imported: render it sanitised), `body_text`, `owner`, `added`, `confirmed`, `state` (`open`, or `held`: answered and no session has it yet), `answer` (`null`, or for `held` {`verdict`, `note`, `at`}), `flags[]` (sentences to show on the item)), `answered[]` (answered and passed on, waiting for the session to close it: `id`, `number`, `title`, `project`, `ref`, `ref_url`, `answer` {`verdict`, `note`, `at`}, `routed_to`, `routed_at`), `finished[]` (closed in the last 3 days, newest first: the same identity keys and `closed` {`at`, `verdict`, `answer_note`, `note`, `by`, `via`}), `settings` (`focus_title`, `focus_projects[]`, `confirm_days`, `stale_days`), `errors[]` (an item file or `page.json` that cannot be read: the rest still show; when the board cannot read the items at all, `error` and empty lists, never `null`). Answer with `POST /api/item-answer` |
| `error` | why the session list could not be read, else `null` |
| `counts` | `{waiting, busy, idle, ended}`: sessions per state, hosts included |
| `hidden` | `{empty, archived}`: sessions left out (`--all` shows them) |
| `sessions[]` | `key`, `name`, `kind`, `state` (`waiting`, `busy`, `idle`, `ended`), `status`, `jobState`, `waitingFor`, `pid`, `sessionId`, `id`, `cwd`, `startedAt`, `lastActivity`, `stateSince`, `repo`, `branch`, `worktree`, `dirty`, `git`, `role` (`primary`, `sub` or `null`), `parent`, `empty`, `project`, `depth`, `owner_items` (refs of the steps it is blocked on) |
| `hosts[]` | `host`, `error`, `sessions[]` (same keys, fewer), `revive_summary`, `revived`, `revive_error` |
| `owner_queue[]` | `ref`, `title`, `command`, `detail`, `url`, `blocked` (sessions blocked), `sessions` (their names), `last_asked`, `last_asked_age`, `where` (`phone` or `pc`), `where_set` (`true` when it was said, `false` when worked out): see [Where a step can be done](#where-a-step-can-be-done) |
| `open_work[]` | `repo`, `number`, `state`, `title`, `stale` |
| `loading`, `queue_error` | only from `board --serve`, which answers from its last copy of the owner queue and refreshes it in the background every 60 s (`GNOMONKIT_DISPATCH_BOARD_QUEUE_TTL` sets the seconds). `loading` is `true` until the first refresh lands, with `owner_queue` and `open_work` empty meanwhile; `queue_error` is why the last refresh failed (the previous copy is kept), else `null`. `board --json` looks the queue up itself and has neither key. |
| `queue_reruns[]` | the heavy-job queue's failed and stopped jobs of the last day not run again since, newest first (at most 10): `id`, `label`, `kind`, `project` (folder name), `outcome` (`failed`, `stopped`, `lost` or `lease ran out`), `rc`, `ended`, `rerun` (`true` when `POST /api/rerun {id}` may put it back in line), `why` (when `rerun` is `false`: a usage stop still holds); `[]` when there are none or the log cannot be read |
| `health` | the session health check's status view: `ran`, `ago`, `every_hours`, `findings[]`, `projects[]` (limits in force per project), `changes[]`, `folder_permissions`, `notes[]` (information that is not a fault, such as no projects root set); `null` when it cannot be read. An app should read `/health.json` instead (below). |
| `login` | the sign-in watch's last pass from the poll (`gnomonkit login status`; a board refresh asks Claude Code nothing): `ran`, `state` (`ok`, `warn`, `urgent`, `expired`, `not applicable`, `unknown`), `text`, `steps[]` (numbered), `earliest` and `expires` (the two end dates, local time), `days_left`, `lapse` (the open lapse: `start`, `cause`) or `null`, `lapses[]` (the last ones: `start`, `end`, `down`), `recovery` (`counts`: `delivered`, `verified_awake`, `no_answer_yet`, `still_signed_out`, `gone`, `skipped`; and the names in `signed_out`, `unverified`, `still_signed_out`, `skipped`), `attention` (`true` while urgent, lapsed or a session is not verified awake); `null` when the poll has not run it in the last six hours |
| `projects[]` | since interjector 1.80.43: every project folder under the projects root (`GNOMONKIT_PROJECTS_ROOT`, the plugin's `projects_root` option, else the profile's `projects.root`) and, since 1.80.46, every project folder the records name (a dispatch session record's project, and a git folder whose Claude Code trust prompt was accepted; a worktree counts as its checkout), also ones with no session, each folder once (paths compared with either slash, no trailing separator, case ignored on Windows), sorted by name: `name` (the folder's name), `folder` (its absolute path), `repo` (`owner/name` of its GitHub origin, read from `.git/config`, else `null`), `has_primary` (`true` when a session on this board is a live primary working in the folder or one of its worktrees), `paused` (`true` when `paused_projects` covers it). Hidden folders and `<name>.worktrees` folders are left out, and so are folders you set aside in the existing trust records: one marked ignore with `gnomonkit trust ignore` (itself or a parent; left untrusted on purpose) and one under a root whose folder-trust level is `never`. With no root set, or one that cannot be read, the records' folders alone; `[]` only when there are none. The pause switch accepts exactly the folders and names this list holds. The health check's status view names a missing root once, under `notes[]`, as information, not as a finding. For a client's project pick-list. |
| `paused_projects`, `paused_projects_from_env` | since interjector 1.80.43: dispatch's `paused_projects` setting as a list (folder names or absolute folders, as set), and `true` when the environment variable `GNOMONKIT_DISPATCH_PAUSED_PROJECTS` sets it, in which case a change from `POST /api/pause` is saved but has no effect until that variable is gone |
| `repos[]`, `repos_state` | since interjector 1.80.43: the signed-in GitHub login's repositories (owner, collaborator and organization member), each `{full_name}` (`owner/name`), for a client's "new project from an existing repository" pick-list. A board request never calls GitHub: it reads a kept copy (`<interjector home>/board-repos.json`). Only `board --serve` refreshes it, in the background, one `gh api --paginate user/repos` call through the shared GitHub pace, when the copy is older than six hours (`GNOMONKIT_DISPATCH_BOARD_REPOS_TTL`, seconds) and no attempt was made in the last 30 minutes (a failure keeps the last list). `repos_state`: `fetched` (seconds since 1970, or `null` before the first good call), `error` (why the last call failed, such as no GitHub login, else `null`), `loading` (`true` while a refresh runs), and since interjector 1.80.43 `truncated` (`true` when the list was cut at its maximum of 1000 names, sorted by name). When the copy can't be written, the server keeps the attempt in memory and still waits 30 minutes before the next call. `board --json` reads the copy only. |
| `usage_orders` | the usage limits and the orchestrator's limit orders: `on` (`true` when the orchestrator may change usage limits on your order: the state of the orders switch), `set` (`true` once the switch was ever set), `project` and `orchestrator` (the project holding the orchestrator role and its live primary's name), `source`, `unknown`, `projects`, `candidates`, `suggested` (for the pick), `log[]` and `unseen` (the latest limit changes), and `limits`: `ceiling_all`, `warn_points`, `ceilings[]` (`folder`, `at`), `shares[]` (`folder`, `share`), `budget`, `unit`, and since interjector 1.80.43 `lifts[]` (`folder`, `week`, `until`: the lifts still in force, `until` the end of the lift's week as ISO 8601 UTC). There is no `usage_orders.session`: read `on` for the switch, and send `project` (not `session`) with `POST /api/orders`. |
| `folder_permissions` | the folder permissions monitor's last pass from the poll (`gnomonkit trust monitor`; a board refresh scans nothing): `ran`, `checked`, `broken`, `informational`, `ignored` (counts), `complete` (false when the folder scan stopped early), `work_list` (`ok`, or `missing` when there is no work cache), `took_s`, `findings[]` (`project`, `severity` `broken` or `info`, `days` open, `kinds`, `text` with the fix), `cleared[]` (`project`, `text`); `null` when the poll has not run it in the last six hours |

### Health check JSON

`GET /health.json` serves the session health check (`dispatch.py health-check`) for an app, with the same
token as `/board.json`. It reads the last run only and never starts one. The keys below are fixed, in the same
way as the board's: new keys may be added, but none is renamed or removed without a major version.

| Key | Meaning |
|---|---|
| `schema` | 1 |
| `ran_at`, `ago`, `every_hours` | when the last run was (`null` before the first), as text, and the interval |
| `ok` | `true` only when a run exists, found nothing, the folder permissions monitor has no broken finding, and the sign-in needs nothing (`login.attention` is not `true`) |
| `login` | the sign-in watch's last pass (the board's `login` keys), else `null` |
| `folder_permissions` | the folder permissions monitor as the run saw it (the board's `folder_permissions` keys), else `null` |
| `findings[]` | `id`, `kind`, `project`, `session`, `role` (`orchestrator`, `primary`, `sub`), `severity` (`alert` or `warn`), `text`, `declined` |
| `limits` | per project: `handoff_budget_tokens`, `orchestrator_budget_tokens`, `compaction_window_tokens`, `model_window_tokens`, `plan_usage_ceiling_pct` (`null` when unset), `sources` (where each limit came from) |
| `recommendations[]` | per finding with a value: `id`, `project`, `setting` (`GNOMONKIT_CONTEXT_BUDGET`, `GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET` or `autoCompactWindow`), `from`, `to` (tokens), `why`, `declined`, `answer` (`session`, `item`, `approve`, `decline`) |
| `orchestrator` | `{session, name}` of the running orchestrator, else `null` |
| `changes[]` | applied limit changes: `at`, `project`, `setting`, `from`, `to`, `by`, `finding` |

To approve or decline one recommendation, send an ordinary answer (`POST /api/answer`) with `session` and
`item` from its `answer` object (the item is `health:<finding id>`) and the answer `approve` or `decline`. It
goes to the orchestrator's queue like any other answer, so each recommendation is answered on its own. The
orchestrator applies an approval with `health-check --apply <id>` (the change is logged and shows in `changes`),
records a decline with `health-check --decline <id>` (the finding stays, marked `declined`, and wakes nobody
until a different value is recommended), and acks the answer. With no orchestrator running, `answer.session` is
`null`: send the answer unrouted, and it waits in the board's Answers section.

### Journal JSON

`GET /journal.json?days=N` (N 1 to 60, default 14; anything else is `400`) serves the activity journal's feed
(docs/JOURNAL.md): core's `journal feed --json`, with the same token as `/board.json`. It is the activity feed
shape, version 1; new keys may be added, none is renamed or removed without a new `version`.

| Key | Meaning |
|---|---|
| `version`, `source`, `generated_at` | 1; `"journal"`; ISO 8601 with offset |
| `days[]` | the newest N local dates that have any entry, newest first: `date`, `totals`, `projects[]` |
| `replies[]`, `errors[]` | always `[]` here (an app keeps its own replies); files that could not be read: `{project, date, error}` (a bad line is skipped, never an error) |
| `totals` (per day and per project) | `entries`, `done`, `running`, `planning` (counts by status), `pull_requests` (distinct numbers), `estimated_minutes`, `actual_minutes` (sums over entries with minutes) |
| `projects[]` | sorted by name, case ignored: `project` (the folder name, the board's project name), `heading`, `intro`, `usage_share` (`null` or `{percent, text}` from the usage allocation), `totals`, `entries[]` (in written order), `day_summary`, `goals_open[]` (`{id, text, ref, opened, met}`) |
| `day_summary` | `null`, or `{accomplished, goals_open, waiting_on_owner, tomorrow_first}` (lists of strings) and `source`: `session` (written) or `script` (built from the day when none was written) |

An entry:

| Key | Meaning |
|---|---|
| `id` | `<project>/<date>/<n>`: n is the 1-based position in the day, stable because entries only append |
| `time`, `title`, `ref` | `HH:MM` or `""`; one line; the work item `owner/name#N` or `null` |
| `kind`, `status` | `task`, `planning` or `note`; `done`, `running` or `planning` |
| `who`, `why`, `commits`, `left_over` | strings, `""` when missing |
| `estimate` | `null` or `{text, minutes, usage}` (minutes an int or `null`; usage `small`, `medium`, `large`, `"<n>%"` or `null`), with `basis` (`session` or `ledger`) and, when the cost ledger had one, `usd`, `pct` |
| `done` | `null` or `{at, text}` |
| `pull_requests` | numbers |
| `actual` | `null` or `{text, minutes, usage, verdict}` (verdict `right`, `low`, `high` or `null`), with `usd`, `pct`, `active_minutes`, `source` (`transcript`, `not measured` or `written`) when measured |
| `items`, `other` | a planning entry's ordered list; lines that fit no field |
| `task`, `by`, `session`, `commit_list` | the record id behind the entry, `session`/`script`/`import`, the 8-character session id, and the commits as a list |

**Replies.** `POST /api/journal-reply {project, date, entry_id?, entry_title?, text}` (text 1 to 2000 characters,
`entry_id` an entry of that project and day; none answers the whole day) runs `dispatch.py journal-reply` in the
board's child: one answer, with the board's proof, for the project's newest primary (with none, the
orchestrator's primary), item `journal:<entry id>` or `journal:<project>/<date>`. It is delivered, acted and
confirmed like any answer (Answers above) and shows in `answers[]`; the journal records that the owner replied.
The words go to the child in a private file that is removed after the run, never on a command line or in the
audit log.

## Archiving what finished

    python dispatch.py archive --finished [--apply]

archives every sub that reported done or whose pull request merged, whatever its age (the other rules
still hold: nothing running, nothing unfinished left behind). `board` already hides such a sub once it has
ended; archiving takes it out of the session list too.
