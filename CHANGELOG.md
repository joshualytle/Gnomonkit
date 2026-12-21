# Changelog

Each entry names the plugins it changes. Versions follow semantic versioning per plugin; the
version guard in the test suite requires a bump whenever a plugin's hooks or skills change.

## core 1.82.60, interjector 1.80.67

- **A lock being deleted is busy, not a failure.** On Windows, creating a lock file whose last copy is still being deleted raises a permission error instead of "already exists". The decisions list, the answer queue, the plan meter and the agent-jobs run lock now treat it as busy and wait, as the owner-items lock already did, instead of failing a writer under contention.
- **The drain tests no longer read this machine's owner items.** Three drain tests now run against a temporary Gnomonkit home, so a machine with real owner items neither fails them nor has its items touched by them.

## core 1.82.59, interjector 1.80.66

- **Review rounds close classes, not instances (new skill `review-rounds`).** A reviewer names the class each finding belongs to and the other instances it found; on the second finding of one class the fix is structural, with a test that fails if a new instance is added, instead of another one-line patch; a pull request gets at most three review rounds before it is parked or its design is revisited; a change that is a security boundary has its design attacked on paper before it is built; optional points never get a round of their own; and a small must-fix fix is confirmed by reading its diff, not by a new review agent. `diff-review`'s output shape carries the class line.
- **Version numbers are assigned, not picked.** `stacked-pr-conflicts` and `ship-through-prs`: a builder never picks the next version number while other pull requests are open against the same branch; the orchestrator fixes the merge order and assigns the numbers in the briefs, or the numbers are taken at merge time.
- **Orchestrated work pays once.** `token-efficiency` and session-dispatch: a helper session reports once, at the end or once when blocked, and every sub brief now says so; the orchestrator batches what it tells the user and hands off at its context budget; the full test suite runs once, where the project says (its CI, or locally where there is none), while locally only the tests the change touches run.
- **A hold is re-checked before it is reported.** `verify-before-asserting`: before saying anything waits on a condition, re-read the condition's current state; a hold has an owner and a re-check.

## interjector 1.80.65

- **Owner items speak of the owner without a gender.** The owner-items guide, the board server, the page data, the dispatch items commands and their tests say "the owner" or "they" instead of "he" and "his". No behaviour changes.

## core 1.82.58

- **Two passages state the rule.** A skill-router comment and a sentence in the Windows development traps skill are reworded to state the general rule rather than one setup's example. No behaviour changes.

## core 1.82.57

- **A job waiting in the heavy-job queue is no longer dropped.** A waiting job, one held while you play included, could exit with "no longer in the queue (released or taken back)" and never run. The queue's state file had been replaced by an empty queue: a process that could not read the file took that for an empty queue and saved it over the real one. On Windows that happened every time a queue pass ran elevated (a scheduled task set to run with the highest privileges): the file it wrote was owned by Administrators, and every normal session was refused it until something replaced it. Now an elevated process gives the owner of the queue's folder an inherited entry on it, so every file it writes there is theirs to read, and mends the files already there; the grant is made through handles that never follow a link, and only to a person's account that owns the folder. A state file that cannot be read, or was written by a newer version, is never saved over or moved aside; a wait on one that stays unreadable ends after 15 minutes with the reason; a waiting job whose entry is gone with no logged removal puts itself back in line under its own number, and a job that was removed says what removed it.
- **Job numbers are never reused, and a finishing job never gives another job's turn back.** After the queue started again, job numbers were reused, and a job still running from before could release the newer job holding its number. Numbers now come from a counter that outlives the state file, a release matches the time the job was asked as well as its number, and a run whose entry is gone is still logged.

## core 1.82.56, interjector 1.80.64

- **Each project's sessions own the owner's items.** An item that needs the owner (a decision, a tap, a step at the computer) lives in its project's file under the Gnomonkit home (`owner-items/<project>.json`) and only that project's sessions change it: `dispatch.py items add|update|rewrite|confirm|close|list` from the project's folder (the owner may name another project). Every item is backed by a work item (`--ref owner/name#N`, or `--file` files one through the owner queue) and carries its priority: the group (broken, blocks, wanted, optional), a rank within the project and a one-line reason. An id is never reused for a new question (`rewrite` gives a new id). Every dispatched brief says owner asks go on the dashboard this way in the same turn, and `done` warns while the session's project has items it has not confirmed or answered items it has not closed. Each change is one locked read-modify-write of the project's file, so two writers never lose each other's edits; a session with no dispatch record is refused, and `--owner` names only one of the project's own sessions.
- **An hourly check keeps the items true, with no model call.** `dispatch.py page check` (started hourly by the watcher's pass while item files exist, and runnable on its own) reads every item's work item in one GitHub call, closes an item only when that read says its work item is done (an issue closed as completed, a merged pull request) and flags one closed any other way, closes nothing when GitHub cannot be read and says so, delivers held answers again, finds open owner steps on GitHub that have no item, and tells each project's running primary which of its items to confirm, update or close (the same reason once a day); past `stale_days` an unconfirmed item is marked as possibly out of date, and an item of a project with no running session says so. An answer no session took goes to the orchestrator.
- **Dashboards read the items from the board.** `board.json` has a new `needs_you` key (the items waiting on the owner in priority order, what the owner answered that a session holds, what finished in the last days, counts), and `POST /api/item-answer {id, verdict, note}` records the owner's answer on the item first, then sends it word for word, with its time, to the owning session by script, no model call (docs/WHAT-NEEDS-YOU.md); an answer over the limits is refused, never cut, and the same words are not sent twice, even from two taps at once. An answer reaches only a session of the item's own project (or the orchestrator, told whose it is, when none runs). A file that cannot be read is named in `needs_you.errors` while the other projects still show. An answered item leaves the owner's list at once and waits for the session to close it. `page now` prints the short list of what needs the owner now across projects.
- **The hand-made owner page can be imported once.** `page import --map F` turns its sections into items of their projects (ids, numbers, titles, answer options, groups, places and bodies kept; work items read from each section's own text), refusing while any item has no project, and compares the result with the page; a trial (`--items-dir`) never touches the real settings or export, and `--force` keeps a backup of each file it replaces; `page render` writes a static export next to the page, never over it. Answers routed from the published page (`answers close`, `answers route-page`, the drain) are also recorded on the items.
- **The plan reads as used.** The board's week section says "<n>% of the plan used this window, resets <time>" instead of the percent left, and core's `work week --json` has `plan.resets_at`.

## interjector 1.80.63

- **The watcher's grant is named.** The session-dispatch skill now says the detached watcher runs from Gnomonkit's own dispatch folder, so its message to the orchestrator's project needs one message grant that only the user adds, gives the exact `gnomonkit grants add` line, and says that until then every decision finding goes to the digest and the owner queue and `watch --status` shows the last message as refused.

## core 1.82.55, interjector 1.80.62

- **Branches nobody finished are handed to their project's session, once.** The close-out pass already removes a branch and worktree that are provably finished. It now also finds the rest: a local or remote branch with commits not on the default branch, no pull request merged at its head and none open, checked out nowhere (`branch-orphan`). Each one goes to the project's running primary, or to its next session, as a brief with the branch's age and last commit. It comes once per branch head and nothing is deleted.
- **Branch counts per project, on the board.** Reconcile counts each project's branches (local or on origin, the default branch left out) and worktrees. The board's new Branches section shows them, and a project over `dispatch.branch_limit` (default 30, settable with `gnomonkit profile set`; 0 turns it off) is a `branch-count` finding.
- **Clean-up never breaks a chain of branches.** Before a finished branch goes, locally or on the remote, it is kept if a stash entry was made on it or an open pull request is based on it. When a squash merge left its head off the default branch, it is also kept if another branch is built on it or a branch under it is out of step with its upstream. A remote branch is kept when the local branch of the same name has commits never pushed.
- **No git command runs inside a worktree during clean-up.** Reconcile, settle and the session sweep read whether a worktree has changes, and which ignored files it holds, from its files. Git is asked only from outside the worktree, with the fsmonitor off. A finished worktree's folder is moved to the holding area, where its files can be put back, and its worktree record is pruned, instead of `git worktree remove`, which runs `git status` inside it. A locked worktree, one where git is writing the index, and one on the default branch or a `keep_branches` branch are never touched.
- **A pull request closed without merging, or merged into another branch, no longer marks its branch finished.** Such a branch is a `branch-orphan`, handed to its project's session, and is never deleted.

## interjector 1.80.61

- **A dispatch watcher pass always finishes inside its timer slot.** The reconcile pass recorded when it last ran only in the state saved at the end of the whole pass. When one reconcile took longer than the timer task's ten-minute limit, the killed pass never recorded it, so every later pass ran the full reconcile again and was killed again. Its due time is now saved before it runs. The close-out pass's own settle step ran a full reconcile the same way and now saves its due time first too. A pass starts no check after five minutes and names the ones it left. The reconcile, which reads every repository, runs last within what is left of that budget (the close-out's settle step stops a minute and a half before it); repositories it does not reach keep their findings and are checked first next time. A watchdog ends a pass still running at eight and a half minutes and records the check it was stuck in (the judge and the send included). That check then sits passes out until its come-back time (30 minutes, doubled each time it holds up a pass again, at most four hours), so what the other checks find is still told even when several checks hang. The lock goes stale at nine minutes, before the task's kill, and the pass that takes over a stale lock logs that the pass before it never finished; a pass removes only its own lock, and two passes cannot both take over one stale lock. The owner queue is read on its own interval across watcher passes, not on every pass.
- **No step of a watcher pass can hang it unnamed.** Every call a pass makes outside itself (the message to the orchestrator, the owner-queue item for a refused message, each digest write, each question to the secretary) now has a time limit of its own that ends before the watchdog, so a call that never returns costs that call, not the pass: a stuck send is retried next pass, a stuck owner-queue call leaves the digest row, and once one digest write hangs the pass writes no more that pass. The tick's own digest rows for held findings are bounded the same way and are a step of their own that a pass can leave out. A call that runs out of its time counts a strike as a watchdog cut would, so one that keeps hanging sits passes out instead of costing its full limit every pass. Every step of a pass has a name, and a hang the watchdog still catches in a step that is not a check (or in no named step) leaves the optional steps (the secretary and the owner-queue item) out of the next passes instead of nothing; a test fails if any line of a pass runs without a name. A first hang in the send or the secretary is retried at the next pass before either sits out. A check that sat out but did not get its turn in the next pass keeps its strike count, a come-back time further ahead than the longest deferral (a clock set back) is ignored, and the watchdog's exit happens even when its log line or its error output fails.
- **Findings that wait too long are raised.** `watch --status` shows an ATTENTION line, and the health check a `watch-lagging` finding, when findings for the orchestrator have waited over an hour to be told or a check has held up three or more passes.
- **`dispatch.py watch --status`** shows whether the watcher's timer is installed, when a pass last completed and its result (with any checks left for the next pass), what it last messaged, and how many passes never finished. It exits 1 when the timer is installed and no pass has completed for 30 minutes. The heartbeat the health check reads is now the time the last pass completed.

## core 1.82.54, interjector 1.80.60

- **The plan Claude Code reports wins over a stale name you set.** When `claude auth status` reports a tier the plan table knows and it differs from the plan name you set or the one imported from the old subscription file, the plan status shows Claude Code's tier and the table's price. Your name and price are shown once as overridden, with their age, on `gnomonkit plan status` and the board, and the owner queue gets one finding for it, not one per pass. Your name still wins while Claude Code reports nothing or a tier the table does not know, and when you set it after Claude Code's last reading, until a newer reading disagrees. `profile show` marks an overridden plan name and price. API credit stays what you set.
- **The import from the old subscription file carries its own date.** Its entry is dated the first of its month, not the day of the import, so an old entry no longer looks freshly set.
- **`plan set --name` without a price takes the table's price for that plan** instead of keeping the old plan's price; renaming the same plan keeps your price.
- **`gnomonkit plan refresh` asks Claude Code again** when the sign-in watch's saved pass is from before the plan was kept.

## core 1.82.52, interjector 1.80.58

- **`dispatch.sub_remote_control` can be set with `gnomonkit profile set`** (and `unset`, and the board's Preferences form). It shipped in the preference catalogue but not in the profile schema, so `profile set` refused it and only an environment variable could set it. A test now keeps any new preference from shipping unsettable: one `profile set` does not take must be on an explicit list of the environment-only settings.
- **A session in the middle of a rebase, merge, cherry-pick, revert or bisect is kept.** A rebase paused with a clean tree on a merged commit read as settled; the files git keeps in its folder while one runs now keep the session.

## core 1.82.51, interjector 1.80.57

- **Finished sub-sessions are cleaned up without anyone asking.** The close-out pass, which the detached watcher runs every pass with no session polling, now also judges ended sessions dispatch has no record of. One titled as a sub is archived (transcript kept) once its work is saved and merged: no uncommitted change, and its branch on the default branch or its pull request merged. Unsaved work, unpushed commits, an open or closed-unmerged pull request, or a branch pushed with no pull request keep it.
- **That check never lets the session's folder run a command.** Tracked changes are read from the checkout's files (the index, sizes, times, the executable bit and link targets and, where those cannot be trusted, the content hashed as git hashes it); what is staged but not committed is git's answer from `diff-index --cached` with no work tree and fsmonitor switched off. Which untracked files are ignored is git's own answer, from `git check-ignore --no-index` run from outside the folder, which runs no command a folder's config can name; if git cannot answer, nothing counts as ignored. Branches are compared from the repository's main checkout, and only for repositories dispatch already works in. Anything it cannot read for certain keeps the session.
- **Nothing that would break a chain of branches is removed.** A session is kept while a stash was made on its branch, an open pull request is based on its branch, another branch is built on its not-yet-merged commits, or a branch under it has commits that are neither merged nor pushed (no upstream counts as not pushed). A pull request counts as merged only when it merged this branch's current head into the default branch.
- **What the pass cannot settle is named once per session.** Each kept session gets its own finding (`closeout:kept:<id>`, a decision, so the watcher messages it once and again only after `dispatch.watch_resend_hours`), with the reason and what settles it. A session that could be the owner's own (not titled as a sub) is never archived by the pass, only named.
- **Subs can start without Remote Control** (`dispatch.sub_remote_control`: `follow`, the default and today's behaviour, or `off`). Off, a sub makes no entry in the Claude app's list; primaries keep Remote Control either way. The board's app-entries line now says how many entries are left, that only a person can archive them in the app, and whether new subs still make them.

## core 1.82.50, interjector 1.80.56, portal 1.2.2

- **One plan status file.** `~/.gnomonkit/plan-status.json` holds the plan's name, tier and price, whether it includes API credit and how much, the session and weekly usage with their reset times, the sign-in end, the bill day and next bill date, an estimate of the included credit left and the watcher's judge route with its reason, each with its source (product, user, derived, unknown) and age. `gnomonkit plan status` prints it, `gnomonkit plan refresh` reads what Claude Code exposes (the plan type and tier from `claude auth status --json`, taken by the sign-in watch in the call it already makes; the status line's rate-limit readings through the plan meter file) and `gnomonkit plan set [--name] [--price] [--bill-day N] [--credit USD]` records what no command can read. The interjector's health check refreshes it once a day, starting no process. A value that could not be read is unknown, never a guess: the shipped plan table fills only a tier's list price, never whether a plan includes API credit. See docs/PLAN-STATUS.md.
- **One shared module.** hooks/gk_planstatus.py (byte-identical in core and interjector) is the secretary's module extended: its raw readers and the judge's call counter (`dispatch/judge-usage.json`) are unchanged, and the credit estimate and the journal's daily cost line (calls, tokens, estimated cost; what came from the API credit and what counts against the plan's usage limits) are read from that counter.
- **A plan change is one finding.** A change of plan name or price between two writes, typed or read from Claude Code, is queued once (after the file is written; a typed alias of the same tier, such as "Claude Pro" for Pro, is not a change) for the owner queue, kept in the file and shown on the board; an unchanged run adds nothing. A plan read from Claude Code also updates this month's row of the plan history the effectiveness report prices by.
- **The hand-kept subscription file is replaced.** `plan.label` and `plan.monthly_usd` now live in the plan status file, with the new `plan.bill_day` and `plan.api_credit_usd`; the effectiveness report, the preference reader and `profile show` read it, and the old file's entry in effect this month is imported once. Onboarding asks for the plan and the bill day once.
- **The board and the journal.** The board JSON has a `plan` view and the page a folded "Plan and usage" section (plan, usage, resets, bill date, credit estimate, judge route); the journal's day view and feed show one judge cost line when the judge counted calls that day.

## core 1.82.49, interjector 1.80.55

- **The watcher's judge is now a secretary with routes.** With `dispatch.watch_judge` on, an `unsure` finding goes to one stateless one-shot judgement on the route `dispatch.watch_judge_route` names: `api` (one Messages API call per finding, standard library only, `dispatch.watch_judge_model`, claude-haiku-5-5 by default, with the key printed at call time by `dispatch.watch_judge_key_command` and never read from the coding tool's own environment variable or written anywhere), `headless` (a one-shot call of the coding tool on your own plan's login: explicit opt-in only, counts against the plan's usage limits; read the vendor's terms on automated use first), `local` (the local agent, unchanged) or `off`. `auto`, the default, uses the api route when a key command is set and the plan status file does not say the plan has no API credit, and rules alone otherwise; it never picks headless or local.
- **One fixed task for every route.** The secretary's prompt lists the kinds that always need the orchestrator (a reviewed green pull request waiting to merge, a sub that ended without reporting, an orphaned claim someone waits for, anything refused for a missing grant or permission, any failure, anything naming the owner or a decision, anything unrecognised) with one worked example each, says "when in doubt, answer orchestrator", and allows exactly two answers. Any HTTP error, timeout, refusal, overload, malformed body or other text tells the orchestrator.
- **A trial before a route is used.** `dispatch.py watch --trial [--route R] [--runs N]` runs a shipped synthetic set (40 findings, half needing the orchestrator, four of them trying to talk the secretary into routine) N times (3 by default, at most 10) and prints misses, the routine findings kept quiet, unparseable answers and time; it exits 1 on any miss. A pass is recorded per machine, route and model in your state folder, and the watcher uses a route only with a pass of 3 runs or more on the current set and prompt (a finding longer than the judge may read is told unasked); otherwise it runs on rules alone and says why (`watch --status`, the pass output, the health check's `judge-rules-only` finding).
- **Caps and a call counter.** Calls are capped per pass (`dispatch.watch_judge_pass_cap`, 10) and per day (`dispatch.watch_judge_day_cap`, 200); past a cap a finding is told unjudged, a day cap of 0 judges nothing, and while the counter cannot be read or written every finding is told; a call is counted before it is sent. Each call is counted per day, route and model (calls and tokens, no finding text) in `dispatch/judge-usage.json`, and the plan status file and counter are described in one shared module (hooks/gk_planstatus.py) the daily plan script also reads.

## interjector 1.80.54

- **The detached watcher's tests no longer depend on the platform or the test order.** They load the session-dispatch script by its path under their own module name (another test could already hold the core hooks' `dispatch` module under that name), and the watch timer test checks the scheduler of the platform it runs on.

## core 1.82.48, interjector 1.80.53

- **A detached watcher replaces the poll in the orchestrator's session.** `dispatch.py watch` runs the poll's checks from its own timer (every five minutes; `watch --install`, registered by itself once an orchestrator is set, `dispatch.watch_timer`) with no session and no model call. Routine findings go to the digest; findings that need a decision become one message to the orchestrator's primary through the path `say` uses, so the message grants apply. A refused message goes to the digest and the owner queue, never round the grant; with no orchestrator running the findings wait for one; a delivered finding is sent again only after `dispatch.watch_resend_hours` (24) if it still stands. While a poll still runs in a session the watcher leaves the pass to it.
- **Routine findings never wake the poll.** Every finding has a class, and only the classes in `dispatch.wake_classes` (`poll --wake`, `watch --wake`; decide, route and unsure by default) end the poll; every WAKE line is headed by its class, and the help says each WAKE exit costs a model turn. The close-out pass's own reports, the health check's notes (a guard's refusal count, a budget trend), a work-log line whose ball is with someone else and the empty heartbeat go to the digest. One of the orchestrator's own work-log lines wakes only once overdue `dispatch.orchlog_wake_hours` (4), at most once a day per line. A finding no rule classes wakes and says `unsure`.
- **A stopped watcher is found without the watcher.** Each watcher pass writes a heartbeat; the health check counts it (or a poll) as the orchestrator's checks running, lists the watcher's timer with the other timers, and reads its scheduled task. When neither has run, its own hourly timer runs the check at once and messages the orchestrator itself (once a day), and the board's health section and the orchestrator's turn-end note say so; the alert says to check the watcher, never to start a poll. A timer task running a wrong script and a primary replaced too often in a day are now decisions.
- **Unsure findings can go to a local agent first** (`dispatch.watch_judge`, off by default; the agent named by `dispatch.wake_digest_command`). Only an exact "routine" answer keeps a finding in the digest; no agent, an error, a timeout or an unreadable answer tells the orchestrator, and the agent's words are quoted as unverified data. The finding reaches the agent between data markers, close-out reports are never put to it, and judging has a time budget per pass: what is not judged in time is told, and a pass saves what it will tell before it judges.
- **Handoffs no longer pass on "restart the poll at each WAKE exit".** The primary's rules and the session-dispatch skill now say: the watcher runs detached and messages you; do not start a poll in your session; if you still run one, start it once and again only after acting on a decision-class wake. A primary's handoff brief and the orchestrator's standing file get one marked rule block at the top saying so, and that it replaces any older instruction to restart the poll; nothing already in the text is changed or removed (a stray or older-looking marker included), and the block is added only when its exact text is not already there.

## core 1.82.47, interjector 1.80.52, supply-chain 1.0.10

- **Hook notes no longer order a skill load.** The skill router's note before and after a tool call is now the skill's one-line rule with its name; the "load this skill with the Skill tool" order and the quoted trigger are gone (core and supply-chain routers), and the orchestrator's situation note names the skills without an order to load one.
- **Rule notes on tool calls are shown once and capped per session.** Core's skill router's rule lines and the lessons that name a file are shown once per session unless their text changed, and at most `notices.tool_notes_max` of them (default 12, 0 for no cap) are added to one session's tool calls; the last one says so. Refusals, guard blocks and guard notes are never capped.
- **No lessons block for scratch files.** An edit in the agent's own temporary folder (a background job's `tmp` folder included), a `scratchpad` folder or the `paths.scratch_root` folder gets no lessons that name the file.

## core 1.82.46

- **The destructive-command interlock reads a script's quoted argument as text.** An interpreter running a script file (`python notes.py add "<a sentence that names a destructive command>"`, also node, ruby, perl and php, the program bare or as an absolute path, quoted or not) no longer has its quoted arguments judged as commands, so a note or a message that mentions a hard reset, a recursive delete or a force push passes. SQL in such an argument is still judged. Everything that runs the words is refused as before: the command itself (plain, after `cd`, in a compound command, with `git -C` or an env-var prefix), a shell or runner given it as a script (`bash -c`, `sh -c`, `powershell -Command`, `cmd /c`, `eval`, `xargs`, `ssh`), a `$( )` or backtick substitution even inside the quotes, a here-document or other stdin fed to the script, a pipe into a shell, `python -c`/`node -e`, a group the shell runs after the script (bash's `>( )`, PowerShell's `( )`, `@( )` and `{ }`), a quoted argument glued to the word before it, and the script under a prefix such as `sudo`. A script that itself runs its argument as a command is not looked into: the interlock reads the command line, not what a script does with its arguments.
- **git's global options no longer hide a hard reset, a force push or a forced clean from the interlock.** Those rules now read `-C <folder>` (quoted or not), `-c <setting>`, `-P` and any `--option` (with or without a value) before the subcommand, in time that grows linearly with the number of options; a hard reset git shows loses nothing still passes.

## core 1.82.45

- **wait-ci counts each check by its newest run.** When one head commit has several runs of the same check (a re-run, or a new run after a pull request's title or body is edited), `wait-ci` and `pr-status` now judge the check by its newest run alone: an older run that was cancelled, or failed, and then replaced by a newer run is ignored, and so is a cancelled job from an older run of a workflow that ran again (its matrix name was never expanded). A check whose newest run was cancelled is answered `CANCELLED`, not `FAILED` (exit code 1), and no log is read for a job that never started, so there is no "HTTP 404" line for it.

## core 1.82.44, interjector 1.80.51

- **A sub's report reaches the primary that started it.** `dispatch.py report` from a sub of another project's primary is messaged to that primary (or, after a handoff, to its successor), read from the session records and never from the sub's brief; the orchestrator keeps one digest line, which wakes it only for a `--blocked` or `--needs-owner` report. A primary that has ended is never the target: the report goes to the project's running primary instead, or, with none, to the orchestrator as before, and the report's printed line says where it went. When a sub finishes (dispatch stopped it after it reported done or its pull request merged, or it ended by itself after reporting done), that primary is told after the cleanup, naming the pull request, its work item and what the cleanup did; the orchestrator's digest gets one line from dispatch, and for a sub of the orchestrator's own primary that line is the only notice.

## core 1.82.43, interjector 1.80.50

- **Predict-then-confirm offers only whole, relevant passages.** A history result is offered as the likely answer only when it is a complete passage (at least eight words, its last line ending a sentence, not cut off by the source or the output limit) and shares the question's key terms; a vague question is judged with its task's words instead of not at all. A cut-off or unrelated fragment is dropped, and with nothing left the hook stays silent instead of holding the turn. A search snippet's leading or trailing `...` marks a window of a longer message, not a cut: the whole sentences inside the window are judged (length and key terms), so an answer inside a long message can still be offered; a source line's words do not count toward the length, a line ending in a colon is not whole, and the result the output limit cut is dropped even when results before it were filtered out. The `blocks.history_check = off` switch now turns the check off at turn end as well as at AskUserQuestion.

## core 1.82.42, interjector 1.80.49

- **The poll wakes the orchestrator only for decisions.** Every finding now has a class: decide, route, bookkeeping or info. Only decide wakes, and route wakes only when no cheaper handler is set (`dispatch.route_command`, new). A work-log line of the orchestrator's own project whose ball is someone else's has its check moved on once by the tick and wakes only if it comes due again; a session near its budget is noted, not woken for; an owner ask already on the owner page (matched by its work item and its own title) is not a finding; a blocked or needs-owner report still always wakes. A ball the tick does not understand wakes at once. The digest heads the tick's lines with their class and folds the older ones into a count, so it reads in one screen.

## core 1.82.41, interjector 1.80.48

- **The turn-end nudge holds only when there is work to start.** A background primary whose sub-sessions still run was held at nearly every turn end, and each hold bought one more model turn whose only content was that it waits. Now the keep-working pass records, for each primary whose subs run, the work it could start, and the Stop hook holds the turn only when that record is fresh and names some, the session set up no wake-up of its own, and the same hold was not just given. Otherwise it leaves a reminder that is read at the next tool call and costs no turn, at most every `dispatch.turn_end_remind_minutes` (60). A sub is counted once even when a resume left it two records, and a retired one not at all.

## core 1.82.40, interjector 1.80.47

- **Wait once, answer once: `gnomonkit wait-ci`, `pr-status` and `wait-job`.** A session that waits for a pull request's checks or a heavy job by sleeping and looking again spends a model turn, at its full context, on every look. `wait-ci [PR]` (or `--run ID` for one workflow run) waits in a plain process until every check on the pull request's current head is final, then prints one answer: green, or each failed check with the failing test names read from its log (pytest, unittest, go test, jest and vitest, numbered mocha-style failures; else the step's `##[error]` lines, never the log itself), and whether GitHub says it can merge and why not. Green needs every check final, none failed, at least one that really ran (only skipped or neutral checks, such as a draft's, answer "nothing ran" with exit 4), a merge state GitHub has worked out (UNKNOWN, or a merge blocked with every check passed and no review asked for, is "not final"), and a second look a minute later that agrees, so one fast check on a just-pushed head is never green alone; a pull request that conflicts with its base branch is answered at once, exit 1. Run in the background, it wakes the session once. Each look is one `gh pr view` through the shared GitHub pace, never from its read cache: the first at once, then one every `--interval` seconds (default 120, at least 60); a rate-limited look doubles the interval up to 15 minutes; a push restarts the wait for the new head; `--timeout` (default 90 minutes) ends it with "gave up" and what it saw last. Logs are read once, only for failed checks. `pr-status [PR]` gives the same answer now, with the review state and the open pull requests stacked on it. `wait-job [ID]` waits for a queue job (default: the session's newest), reading only the queue's own files, and prints its exit code and the last useful lines; the queue now keeps a test job's last 40 output lines in its log entry (`tail`) for it, and `--log FILE` reads another job's output file. All three only read: they never re-run, start or cancel CI and never merge. The brief's GitHub and heavy-job sections, the turn-end nudge and the session-dispatch skill now name them in place of sleeping and checking again. See docs/WAITING.md.

## interjector 1.80.46

- **The board's project list is filled when no projects root is set.** `board.json` `projects[]` now holds, besides every folder under the projects root, every project folder the records name: a dispatch session record's project and a git folder whose Claude Code trust prompt was accepted (a worktree counts as its checkout). With no root set, those alone; with one, the union, each folder once (paths compared with either slash, no trailing separator, case ignored on Windows). Folders marked ignore or under a `never` trust root stay left out, and the pause switch accepts exactly what the list holds. The health check's status view names a missing projects root once, as a note (`notes[]`), not as a finding (docs/WHAT-NEEDS-YOU.md).

## core 1.82.39

- **A switched-off Windows Update that keeps coming back.** The Windows development traps skill has a new section for machines that deliberately keep Windows Update off: the update orchestrator can be started again by the Microsoft Store install service's app-update scan, the Store's operational log names the process that started it, and the fix is to disable the install service's scan, retry and wake tasks and Store automatic app updates in the same re-enforcer, recording each previous value (including "not set") so the way back restores exactly that. The cost, Store apps unpatched until updated by hand, is stated.

## core 1.82.38, interjector 1.80.44

- **The published tests run on their own.** The game-mode GPU test no longer imports the release check's scorer, which is not published, so the exported suite is collected and runs; the scorer's own tests stay with the release tooling. A test of the release tool fails when any published test imports a module only unpublished files provide.
- **Comments and examples state the rule, not one installation's history.** The interlock's long-line limit and branch-delete note, the local-model gate's reason, the queue brief's rerun line, the routine-timer and start-load notes, the production-impact skill's example step and path list, and one what's-new note are reworded. No behaviour changes.
- **README and docs.** A README section covers session dispatch, the heavy-job queue, the board, game mode and local agents; docs/QUEUE.md, docs/PREFERENCES.md and docs/RAM.md no longer link to files that are not published.

## core 1.82.36, interjector 1.80.43

- **The board carries what a client needs for pick-lists.** `board.json` gains `projects[]` (every folder under the projects root, also ones with no session: `name`, `folder`, `repo`, `has_primary`, `paused`), `paused_projects` and `paused_projects_from_env`, `usage_orders.limits.lifts[]` (`folder`, `week`, `until`) and `repos[]` (`full_name`) with `repos_state`. The repository list is one paced `gh api` call made in the background by the board server at most every six hours (30 minutes after a failure), never by a board request. A new owner switch, core's `paused set FOLDER on|off`, pauses or resumes one project; the board's `POST /api/pause {folder, on}` runs it with the board's proof, and it is logged with Undo in `gnomonkit switches`. The board pauses only a project `projects[]` lists, and a resume that another entry still covers says which entry. `projects[]` leaves out folders marked ignore or under a `never` trust root, and `repos_state.truncated` says when the list was cut at 1000. Nothing existing changes meaning (docs/WHAT-NEEDS-YOU.md).

## core 1.82.35

- **The CI-runner guard refuses padded or oversized input instead of timing out on it.** A hook stopped by its own time limit lets the call through every guard, and some of this guard's patterns could be made to run that long. The job-line pattern and three shell-command patterns no longer run across blank lines (they took quadratic time on text padded with line breaks). The shell rules that look for a start word (`gh`, `>`, `tee`, `docker` ...) and then a rule later in the same command, and the raw push and run reading, now try only the first start of each command, so a command repeating `gh ` thousands of times is read once instead of once per repeat; they find exactly what the plain patterns find. A shell command over 32 KB is not read in full: while the allow list, a hosted-CI share or budget is set, or the command names one of those settings or the personal profile, it is refused with a note to put the long text in a file, whatever it holds; an ordinary long command, such as a big text written into a file, is refused too while a check is on (an accepted false refusal). The patterns that find a `cd`, a script run and a `runs-on` line still see every kind of white space but the line break (a no-break space, a form feed or a lone carriage return among them), as they did before. A command over 8 KB counts as one that can write when it names a protected setting. A `cd` no longer grows the folder path past 4096 characters. A GitHub-style workflow over 512 KB counts as holding a job before any pattern runs. A workflow without a plain `runs-on` line is read by a strict line reader with caps on line length, line count and its own steps and a time check between steps; a quoted, flow-style or escaped `runs-on`, a job without `runs-on` (a reusable-workflow job among them), or text the reader cannot follow now counts as a job. A workflow path written with `.`, `..`, doubled slashes, trailing dots or spaces, `::$DATA` or through a linked folder is recognised, and an Edit reads the file in the session's folder. A refusal stands when its log entry or message cannot be written. Every change refuses more or as before: an edit of a workflow that keeps a job, self-hosted or not, is refused as it was.

## core 1.82.32, interjector 1.80.42

- **Far fewer GitHub calls from the board, the poll and sessions.** The work list, the owner list and the roadmap each listed a repository's open issues through GitHub's GraphQL API, once per view and per project on every board build. Now one read of a repository's open issues serves all three (core's `_gh_snapshot`): it goes through the REST API with conditional requests (each page's ETag is kept and sent back, and GitHub's 304 Not Modified answer costs no budget), an issue's comments are read again only when the issue changed, and the answer is reused for `github.list_cache_seconds` (300) unless a write from this machine went to that repository since, through Gnomonkit's own commands or a `gh` command a session typed in its shell (any `gh` command not known to only read counts as a write, noted before and again after it runs). The kept copies are created readable by the user only (on POSIX; on Windows the profile folder's own permissions apply), and pages no read used for a day are deleted. A caller that acts on the answer (a claim, filing or closing an ask) passes `fresh` and always asks, still conditionally; a list for display may be minutes old. The roadmap's closed items and milestones are conditional REST reads too. `repo view` answers (name, default branch, merge methods) are kept for `github.stable_cache_seconds` (one hour) for the callers that take them (a merge's method, the poll's default branch, a project's name); a write to the repository's own settings drops them, and a read of the visibility is never kept that long. A read that names its repository is shared across folders. `dispatch.py merge` remembers the pull request it merged, so no pass asks its state again. `gnomonkit github usage` counts the 304 answers apart and, for each call the pace refused, names the caller that made the most calls in the two minutes before it. With the pace off, lists are read as before.

## core 1.82.31

- **A failed or refused stop call marks no job as stopped by its session.** Such a call stopped nothing, so it marks nothing: a hook on the failed call drops its note, and a note counts for 10 seconds at most. A job lost to a crash or low memory right after it is still rerun by the tick.

## core 1.82.30, interjector 1.80.41

- **A job its own session stops is not run again by the tick.** A new hook on a session's own call that stops a background task (TaskStop) notes which of that session's running heavy jobs are alive before the call and, after it, logs each one whose process went with it as `stopped by its session` (`stop_reason: "owner"`), at once, so a session that ends right after does not turn it into `lost`. The orchestrator's tick makes no finding of such a job and never wakes the session for it; `queue rerun` by hand still works. Only that stop call counts as evidence: a crash, an out-of-memory kill or a signal while the session runs, a kill by the memory watch and a shell-call timeout are logged as `lost` or `stopped` as before, and the tick reruns them. The evidence is that the session made a stop call while the job ran, not which task the call named.

## core 1.82.29, interjector 1.80.40

- **The game throttle covers the processes agent sessions start by themselves.** The queue lowered only the commands it started, so language servers, analysis servers, MCP helpers, code generators and test runners a session ran straight kept normal priority on every core during play. Now each memory-watch pass during play finds every process below an agent session by ancestry (a session Claude Code records, checked against its start time, plus names in `game.session_names`), never by a list of tool names, and puts it at below-normal CPU and low I/O priority and off the logical processors left to the game (`game.cores_for_game`: a quarter of them by default, 0 for priority only). A process that starts during play is picked up by the next pass. When play ends exactly what was changed is put back, only while the process is still the one recorded; nothing is stopped or suspended, and the game, the foreground app and the names in `game.throttle_never` are never touched. `ramwatch status` says how many processes it holds and how many cores are left to the game. `game.session_throttle` turns it off.

## core 1.82.27

- **The grants guard refuses more ways of reading the board token.** Independent reviews found commands that read it and passed. A search whose option hid the file as its pattern (`-ex FILE`, a word after `--`, a colon-bound PowerShell parameter, an option the guard does not know) now leaves every word scanned; searches by other tool names (ag, ack, ugrep, ug, pcregrep, `busybox grep`, `fd` with an exec option, `git -C DIR grep`) and searches inside a loop, an `if` or a group are seen as walking searches; a file filter spares the token only where it is an option; a search of the folder before the last `cd` (`~-`, `$OLDPWD`) is refused, and a `cd` inside a loop body or an `if`, which may never run, is followed both ways: later words are checked against the folder before it and against the one after it (when it moves toward the token's folder); a path ending in the token's name under an unresolved folder is refused, and the token's Windows short name is protected like the other names. A line-level backstop reads the whole line as text, so the spellings the word scan does not follow are refused too: 8.3 short names, trailing dots, `./`, `x/../` and doubled slashes, PowerShell variables and `${env:...}`, `Join-Path` pieces, `$(...)` inside a path, exported or prefixed variables, interpreter code naming the pieces, and a walk of the Gnomonkit folder handed to a reader (`find ... | xargs cat`). It takes time linear in the line's length, every glob match in the guard now compiles a long pattern word in linear time too (a long run of unclosed `[` made the library's matcher quadratic), and one deadline covers the whole decision: past it, the command is refused with a plain message to split or shorten it, well before the hook's timeout, past which every guard is open; long ordinary commands stay far below it. Past its own time budget the backstop refuses only a line that names both folders. The plugin's own interjector folders are not that folder, and the word `interjector` as part of a longer name, or in its own program's text option or search-pattern position (a commit subject, a pull request title or label, a test selection, a `grep` or `git grep` pattern), passes when the program word is a plain name first in its command, the command has no here-document, the line does not read the shell's last-argument variable (`$_`), and nothing but plain folder changes runs before it on the line (anything else could change what that word runs) beside a path under the Gnomonkit folder. Nothing refused before this change passes now, and a set of ordinary searches, reads and dispatch or test lines is tested to stay allowed. Known gaps, left to per-session board tokens (#911): `cd -` then a relative glob; names joined from string pieces or encoded at run time; the folder of a named file in that folder, taken with a path operation; a variable that holds the Gnomonkit folder itself, followed by a glob; a walk handed to a reader whose root does not name the Gnomonkit folder; copying, archiving or diffing the Gnomonkit folder whole with a tool the guard does not list; a link or drive letter made in the same line; and interpreter code that walks or globs the Gnomonkit folder.

## core 1.82.26

- **A quote read in the wrong place no longer hides the rest of a command from the destructive interlock.** Its shell splitter took a backslash and a backtick as escapes inside double quotes in every shell, so in bash `echo "<backtick>date<backtick>" && <command>` (and in PowerShell a quoted path ending in a backslash) swallowed the closing quote and no rule saw what followed. The splitter now also reads the line as the shell does: each shell's own escape only, inside quotes and outside them; a `"` inside `$( )` that does not close the string around it; bash's `$'...'`; a lone `&` as the end of a command; arithmetic `<<`; and a quote that never closes as a plain character. It also looks inside bash's `<( )` and PowerShell's `( )` and `@( )`. The rules keep every match either reading finds, so the change only adds refusals, and the branch-delete and hard-reset passes need both readings to agree. Inside a substitution it also skips a comment (and a PowerShell block comment) and a `${...}`, so a `)` in them no longer ends the substitution early, and it counts parentheses and brackets inside arithmetic. Each substitution and each command segment is read once however many readings find it, and a rule is searched only where its required text is. One 20-second deadline covers the whole decision, the branch-delete and hard-reset pass checks included, and a command longer than 8,000 characters is decided in a child process stopped at that deadline: a decision not made in time is a refusal, never let through by the hook's own timeout.

## core 1.82.25, interjector 1.80.38

- **Each project gets a reserved share of the hosted CI minutes.** `delivery.hosted_ci_shares` (`<repository>=<minutes>` a month) with `delivery.hosted_ci_account` (a user, or `org:<name>`) sets each project's share; what the shares leave of `delivery.hosted_minutes_budget` is the pool every repository of the billing account without a share draws on together, so no project's use reaches another's reserved share (an empty pool lets a first run through until some use is recorded). The use comes from the account's billing usage report (read with `gh api`, kept for 30 minutes; Windows minutes count twice and macOS minutes ten times, as the allowance counts them). Past its share, the CI-runner guard refuses a push, a pull request or its merge in a repository with hosted jobs (a push that sends a `[skip ci]` head passes), and any workflow run, rerun, job rerun, dispatch or release, until the month ends. It reads each command of the line on its own, through wrappers and `bash -c`/`cmd /c`/`pwsh -Command` strings, and judges the repository the command acts on. Near the share (`delivery.hosted_ci_warn_pct`, 80 by default) the session gets a note. The health check raises a finding for each project near or past its share, and an alert when the report has not been read for 6 hours (then only shares already used up stay refused); the board and `gnomonkit ci usage` show each project's use against its share. Agents can't change these settings. When the use can't be read nothing is refused, and the account's own spending limit stays the hard stop.
- The CI-runner guard no longer refuses a read-only `grep` of a `.py` file that names one of its settings; it used to read the file extension as the `py` interpreter.

## core 1.82.24

- **A queued test job that ran no tests is a failure, not a pass.** `gnomonkit queue run --kind test` runs the command through a relay that passes its output through unchanged and keeps its tail. When the output shows no test ran (the interpreter cannot import the test runner, the runner collected 0 items or deselected them all, or it says it found none) and no run in the job reports a test that ran, an exit of 0 becomes 1, the result line says `RAN NO TESTS` and why, and the log entry and `queue list` keep the reason. Every runner it knows a zero-test marker for (pytest, unittest, jest, vitest, go, dart, dotnet, cargo, mocha) also has a "tests ran" pattern, so a run with tests next to an empty one stays a pass; output it does not know keeps its exit code. A stop sent to the relay reaches the test command, and a crash code keeps its value. The test command's output now goes through a pipe, so a runner that checks for a terminal drops its colours and progress bars; a window job (or a window or minimized launch) is run as before and not judged.

## core 1.82.23, interjector 1.80.37

- **A hard reset that loses nothing passes the destructive interlock.** `git reset --hard` goes through without `# interlock-ok:` when git shows no uncommitted change to a tracked file, no edit hidden from status (assume-unchanged or skip-worktree), no merge, rebase, cherry-pick, revert or bisect in progress, nothing outside git where the target puts a file or folder, and every commit of HEAD still reachable from the target, another branch or a remote-tracking branch. Only a plain reset, in a repository without submodules, with nothing before it but `cd` into an absolute (or `./`) folder joined by `&&`, is read; anything else keeps the block. What the rules match is unchanged.
- **An acknowledged re-issue answers its refusal.** The interlock logs it; the health check's guard-repeats finding and the dispatch alert leave out a refusal answered by the acknowledged re-issue of the same command, in the same folder and session, and the finding says how many. The match uses a keyed fingerprint of the command, never its text, so an acknowledgement of another command answers nothing; the log keeps no more of the command than before. A payload the hook cannot read logs only the kind of error.

## core 1.82.22, interjector 1.80.36

- **While the user plays, the heavy-job queue backs off.** Game mode now lets only `game.heavy_slots` heavy jobs run at once (default 1; 0 keeps the normal slot count), a job that has to wait says so, and a light job takes no slot. Jobs start at below-normal CPU priority as before, and when play starts the commands of jobs already running drop to below-normal CPU and low I/O priority too; they go back to normal when play ends. A `queue run` job follows play itself, and the memory watch applies it each pass, so a child a job starts later is covered. Only jobs the queue started are touched, never a lease handed to a session, and never the game or the app in the foreground: a process counts as a job's child only when it started after its parent (a parent pid can be reused), and a process on the games list or in the foreground is left alone whatever tree it seems to be in. A lowered process is remembered with its start time until it is put back: a process list that could not be read, or a refused restore, is tried again on the next pass, and a child that outlives its job (a build daemon, an emulator's server) is still put back when play ends: by the next pass of any job's follower or the memory watch, by `ramwatch game off`, at once when its job ends, is cancelled or is taken back after play, or by a small background helper (`queue game-restore`) that waits for play to end, so no memory-watch task is needed. Every stored pid (a job's, a lowered process's, the helper's) is checked against its start time before anything acts on it: a job whose pid another program took over is taken back (its slot freed), never ended or lowered; when the process now holding the pid cannot be opened, its start time is read from the system process list, and one still unreadable there counts as another program's for taking the turn back (never for ending or lowering). A process whose start time cannot be read lowers nothing and is named in the status. `queue list` and `ramwatch status` name every process still lowered. On Linux and macOS only root can raise a priority again, so there a running job is lowered only as root. `queue list` prints `game mode: 1 slot, low priority` while play lasts, and the board's game-mode line says the same.
- **Nothing that draws starts during play.** An app drive, an emulator or any other window job renders on the GPU the game uses, so it now waits until play ends even when it would run on the agents' hidden desktop or a virtual display (`waiting: the owner is playing`). Only a project recipe that runs it hidden (`game.window_jobs` = hidden) still lets it run, as before. A job that computes or renders on the GPU without a window waits too: `queue run --gpu`, `--kind gpu`, or a command with words from the new `game.gpu_commands` (a local model server or run, a hardware encode); everything else keeps running.
- **A failed game-mode reading is "unknown", not "play ended".** When a pass cannot read game mode, the last reading stands: the throttle stays, nothing is trimmed and no VM cap is lifted until a pass reads it again; a `queue run` job's own follower changes nothing either.
- Tests use a fake game-mode probe, process list, priority setter and VM commands, and synthetic names only.
- **Game mode no longer empties a running game's memory.** The memory watch trimmed every process's working set once on entering game mode, and a game found by its process, a full screen or a load is noticed minutes after it started, so the trim hit the game itself. The entry trim now runs only when game mode was switched on by hand (`ramwatch game on`) since the previous pass, and no game on the games list or in a game library, no full-screen app and no launcher's running game is seen: switching it on by hand mid-game, or after a restart, no longer empties the game's memory.
- **Virtual machines count as load during play.** A VM's work is not in the process list, so a busy VM's load is invisible there. The memory watch now reads the hypervisor's own counters (on Windows the Hyper-V Hypervisor logical-processor total and each virtual processor's run time, one short `typeperf` read, never per-thread counters) and shows each VM's share of the host in `ramwatch status` and the history; where the counters do not exist it says `not measured`, never 0 (`ram.vm_cpu`). When play is on and a VM uses more than `game.vm_cpu_pct` of the host, that is a finding naming the VM, and a configured `game.vm_throttle_command` caps it once (refused when `game.vm_undo_command` is empty, so no cap is left with no way back). The cap is lifted by `game.vm_undo_command` when play ends, by the same reading that puts the queue's jobs back to normal; a failed undo is tried again each pass (a corrected `game.vm_undo_command` replaces the one stored with the cap, and the status names the command that ran; when the two differ and the new one succeeds, the cap stays listed as `to CHECK` and no pass runs an undo for it: the user checks the VM, runs the stored undo only if it is still capped, then `ramwatch game vm-release --lifted <vm>`, which clears only such a record), and until it is lifted `ramwatch status` and `queue list` name the capped VM. `ramwatch game vm-release` lifts the caps at once. Every result is logged to `game-vm.jsonl`. The counter read and every cap or undo command have a hard time limit (killed past it, read as not measured or a failed cap, never holding the watch), one pass's commands share a time budget, a pass and a release never run at once (a lock), and the counter tool's output is read in the console code page.

## interjector 1.80.35

- **A merge no longer fails for the shared GitHub pace.** `dispatch.py merge` is a priority call in the pace, but its check for open pull requests that target the branch it deletes was a routine read: when other sessions had used the pace up, that read was refused and the merge refused itself ("could not check what targets ..."). The check, before an open pull request is merged and before the remote branch of one merged earlier is deleted, now takes the merge's priority. The local-branch cleanup after a merge stays routine: on an empty pace it keeps the branch, and a later sweep removes it.

## core 1.82.21, interjector 1.80.34

- **Fewer GitHub calls from sessions and the tick, and a record of where they come from.** Every session and scripted pass on a machine shares one GitHub login, and with it the hourly budgets (REST and GraphQL apart) and the secondary (burst) limits. The shared pace (`hooks/gk_ghpace.py`) now:
  - records every call it makes in `gh-calls.jsonl` under the Gnomonkit home (time, the command that ran gh, the scripted pass that started it, the session role, the gh command words with no free text, REST or GraphQL, and how it ended), and a shell hook (`hooks/gh_record.py`) adds the `gh` commands sessions run themselves, marking `--watch` loops. `gnomonkit github usage [--hours H] [--json]` sums the record up: calls per hour, per API family, per caller and per command, refusals by kind, reads repeated within five minutes, and cache hits counted apart;
  - answers a read from a shared cache when the same read (same arguments, same folder) was made in the last `github.read_cache_seconds` (default 60; `GNOMONKIT_GH_CACHE_SECONDS`, 0 turns it off). Only reads for lists and views take a cached answer (core's work and owner-queue lists); a read a decision rests on (a merge, a branch delete, a session called finished, filing an owner ask, closing settled ones) always asks GitHub. Any write through the pace starts a new cache generation, so no older answer is served and a read that was on its way during the write is not kept; with the cache off nothing is written to disk;
  - tells GitHub's two refusals apart. A secondary (burst) limit keeps the shared cool-down. A spent hourly budget is no longer retried: the pace reads `gh api rate_limit` (free) for when it resets, and until then every session's calls of that kind are refused at once with the reset time, while calls of the other kinds still go.
- The tick's stop pass asks for a pull request's state through the pace (it went around it before) and remembers a merged pull request, which is never asked about again; it is remembered by its repository and number, never by folder, so a re-cloned, re-pointed or removed folder cannot answer for another repository's pull request, and a bare number whose folder's repository cannot be told from its git remotes is asked every time. Any other state is asked every time (a closed pull request can be reopened). The open pull requests checked before a branch is deleted are always read fresh, and a refused read now says why.
- `dispatch.py list` and the text board reuse an owner queue read whole in the last three minutes by any process, instead of reading every repository's queue on each run; `dispatch.py list --no-owner-queue` makes no GitHub call at all (no owner steps, no stop pass), for a reader that polls. A repository named with `--repo` keeps its visibility on disk for two minutes (a folder's repository keeps its 15). The scripted passes name themselves in the call record (`GNOMONKIT_GH_CALLER`), and a session started from one does not inherit the name.
- The task brief's GitHub section asks for no CI polling loops: check once, then wait for the notice.

## interjector 1.80.32

- **A retired primary is stopped once its successor holds the state, even after other sessions messaged it.** The stop pass kept a retired primary running for good as soon as any message reached it after the handoff, and subs and the successor always send some, so a retired primary stayed on the phone. It is now stopped (and closed out) when it is idle with nothing waiting for it, the successor the handoff started runs and has finished a reply, no running sub still reports to it, and the user has not typed into it for `orphan_grace_minutes`. One whose transcript cannot be read is kept.
- **A retired primary's leftover worktrees no longer keep it in the session list for ever.** Every worktree of a primary was "kept for review", so a retired or superseded primary with one leftover worktree was never archived. Once it no longer runs, its clean, merged worktrees are removed like a finished sub's (to the holding folder), a dirty or unmerged one and an open pull request it recorded are handed to the project's current primary (the worktree kept on disk), and `archive` then takes the session. A running retired primary, the current primary and a tab are untouched.
- **A sweep step that fails is counted, explained and not followed by a step that cannot work.** A worktree Windows would not move is tried once more after a short pause; if it still fails, the result names what holds it (a file open in it, or a process whose working folder is inside it, read without changing anything) or says that no process this user can read does, and never gives a command to stop it. Its branch is then not tried. The summary line says `done N, FAILED M` and lists each failure, and the tick's close-out pass counts failures, reports them as errors and adds one digest line when the set of failures changes. A locked worktree is kept for review with the unlock command, and a locked record whose folder is gone is no longer reported "pruned" while git leaves it.
- **`sweep --only` takes several ids and refuses one it does not list.** One value may list several (`--only a,b`); an id the sweep does not list, or an `--only` that names no id at all (an empty value), refuses the whole run with nothing done; the report shows only the selected items.
- **The Claude app entries are one line with a count.** Claude Code documents archiving a Remote Control entry only in the app, so `list`, the board, the reports and `app-entries` now carry one line with the count and that source instead of naming entries; `app-entries --list` names them all.

## interjector 1.80.31

- **The watcher's one alert is never lost.** The alert is sent before anything is written. A dispatch folder that cannot be written no longer stops it, and the boot is marked as alerted only when the alert really went out. A revive result with an error, or none at all, also keeps the watcher trying and leaves a line in `revive.log`.

## interjector 1.80.30

- **One alert, not one per retry.** When the session list cannot be read after a restart, only the logon run alerts at once. The watcher retries quietly, with one read per retry so its loop is not held up. It alerts once if an hour of retries never got to check, and remembers that for the boot, so a watcher started again does not alert a second time. A revive that raises is retried too, and a dry run's message no longer promises a retry.

## interjector 1.80.29

- **A failed first read of the session list after a restart is tried again, never a silent stop.** Right after a restart `claude agents` can time out or fail while Claude Code's daemon starts. Revive now tries the read again (four tries, twenty seconds apart) before it gives up. If it still cannot read the list, it says so, alerts, and the watcher tries again on its loop. The watcher alerts once if an hour of retries never got a run of its own to check. A run that ends with the daemon still not started says that sessions may be missing from its report.

## core 1.82.19, interjector 1.80.28

- **After a restart, every session that was running comes back, busy ones included.** Revive's first look can come before Claude Code's daemon has started again, and then the session list is read from what the restart left behind: a session that was mid-turn can still show a process, or show "failed" before the daemon has written when it ended. Revive now trusts no process the list shows until the daemon has started since the boot (its `daemon.status.json`), counts a "failed" session with no end time as killed by the restart, and, when its first look came before the daemon, looks again after its first resume (which starts the daemon and lets it settle the rest), up to three looks. Subs follow the same rules as primaries.
- **Two revive runs at once no longer leave a restart unchecked.** A run that finds another run's lock now waits for it (the logon run up to 15 minutes, any other run up to 2) and then checks for itself under the same restart: a logon run that comes after the watcher's run of the same boot keeps that run's restart time instead of starting a new one. A run that still cannot get the lock says which process holds it and for how long, and the logon run alerts, instead of "nothing done". The watcher does not wait for the lock: it tries again every five minutes, for up to an hour, until a run of its own has checked. While the daemon has not started, revive looks again even when its first look resumed nothing. A primary missing from the list gets no successor: the report names it as having no primary, and an alert goes out. A stale lock is taken over by one run only, and a run removes only its own lock.
- **A primary resumed after the restart that has ended since is resumed again.** Claude Code retires a background session left idle for hours; a primary that revive resumed and that then ended this way, with nothing ending it on purpose, is no longer skipped as "already resumed after this restart": the next revive run (by hand, the logon task or the start pass's restart event) resumes it with a brief that says what happened. A sub is not resumed again this way.
- **Every session that was running at the restart and is not resumed is named, with why.** The run's output (and so `revive.log` for the logon run) prints `not resumed: <name> (<id>): <reason> [it ran: <evidence>]` for each one, whether or not `--all` is given; the summary counts them; `revive.json` keeps the list for `revive --status`; and each is written to the audit log as `not resumed`.
- **After a restart, sessions that were busy when the computer went down come back, and so does every project's primary.** A session that was mid-turn at a restart was killed by it, but Claude Code's record of it can say otherwise: the job is marked failed during the shut down (before the boot), or rewritten when the daemon starts again after sign-in, and cleanup could settle a sub that sat quiet behind the sign-in screen as one that stopped by itself. Revive now also looks for evidence: the session's transcript was written, or the watcher's new heartbeat (`dispatch/alive.json`, every five minutes) saw its process, within `dispatch.restart_window_minutes` (default 10, twice the heartbeat period) before the computer went down. When it went down comes from the system log (on Windows the shut down records; an update that restarts more than once counts from its first request), else the last heartbeat, else the boot. Such a session is resumed whatever its last state says; one that reported done, merged, was stopped, retired or handed off stays ended, and cleanup waits for revive before settling a sub the restart may have killed.
- **Every project that had a primary when the computer went down has one running after the pass, or the report says why.** A primary that cannot be resumed gets a successor, started the way a forced handoff does and seeded with the old primary's own brief and its transcript path; a paused project, or one a start rule left (a usage stop, a ceiling), is left. The run reports the count (`primaries: N project(s) had one when the computer went down, M have one running now`), and a primary it left is recorded with why.
- **The "orchestrator is not running" step names the right session**: the newest primary of the orchestrating project that the session list shows, never an older record the list no longer has.
- **`revive --status` says why the computer restarted** (a planned update restart, a restart or shut down someone asked for, a power loss or crash, or unknown), when it went down, the window used, and the primaries counted before and after.

## core 1.82.18

- **A project allowed to use CI runners can register or start a runner on another machine over ssh.** The CI-runner guard found the project from the first `cd` in the whole command, so a folder inside an ssh remote command (`ssh <host> 'cd /srv/runners/actions-runner-<repo> && ./config.sh ...'`) counted as the project and an allowed project was refused. The project is now found from the part of the command that runs on this machine (the session's folder, or a local `cd` before the ssh), and the remote command only says what is run. A project off the list is still refused, and a remote `cd` into an allowed project's path no longer lends that project's permission to a project off the list.
- **`--repo owner/<name>` is matched to an allowed folder's own repository.** The guard compared the repository name only with the folder names on the list, so a checkout whose folder name differs from its GitHub name was refused, and `ci request` then found the folder already allowed and had nothing to file. A `--repo` now also passes when the session's allowed project, or a folder path on the list, has that repository as its `origin`. Anything else naming a repository is refused as before.
- **A comment, title or commit message that mentions a CI command is no longer refused.** The quoted value of a `gh` or `git` text option (`--body`, `--title`, `-m` and the like) is words, not a command, so `gh issue comment ... --body 'gh run rerun was refused'` passes. A value that runs something (`$(...)` or a backtick) is still checked, as is everything outside the quotes.

## core 1.82.17, interjector 1.80.27

- **Game mode keeps local models off the GPU for the whole of play.** The release check's scorer (`scripts/release_triage.py`) now asks the local-model gate before every request: while game mode is on, `--scorer auto` moves to the cloud model (or patterns only when there is none), and a local scorer named with `--scorer ollama` or `command` stops and patterns score the rest; `game.local_models = cpu` sends no GPU layers instead. A test lists every model request and local-agent command in the repository and fails on one that does not ask the gate. The memory watch no longer unloads only once at the start of play: every reading during play reads the model server's `/api/ps`, unloads any model on the GPU that came back (a model run on the CPU only is left alone), names the processes connected to the server when it can, and logs each unload in `ram/game-models.jsonl`. `ramwatch status` says "none is loaded on the GPU" only after such a read showed nothing left, with when it was checked; otherwise it says what is still loaded, or that nothing has been checked yet.

## interjector 1.80.26

- **The close-out pass no longer touches a running session's work.** `tick-closeout`, `sweep`, `close`, `done`, `merge` and the tick's settling of reconcile findings now keep, and say why in their "kept" line: a worktree with a running or waiting queue job in it, the working folder of a live session or of its sub, a branch checked out in such a worktree, recorded by a running session or with an open pull request (being contained in the default branch is not enough while its session runs), and everything when the session list cannot be read. A remote branch is checked against the remote just before it is deleted: one that is already gone counts as settled, one whose tip moved since the last fetch is kept, and a delete the remote refuses is kept rather than reported as a failed step. `dispatch.cleanup = off` (or `ask`) is the switch that turns the pass into a report; `--no-closeout` only skips the poll's run of it.

## core 1.82.16

- **Neutral wording in core's skills and hooks.** The same rewording as interjector 1.80.25 for core: two skills and the heredoc guard's comments state their reasons in general terms. No behaviour changes.

## interjector 1.80.25

- **Neutral owner wording.** Help text, comments and skill text that used a gendered pronoun for the owner now say "the owner" or "their", and a few comments state their reason in general terms. The `answers close --text` help and the prefix on a journal answer sent to a session ("The owner's words, verbatim:") change wording; nothing else changes behaviour.

## interjector 1.80.24

- **Every owner-queue step says where it can be done, on a phone or at the computer.** Each row carries `where` (`phone` or `pc`) and `where_set`. `needs-owner --where phone|pc` says it when filing; otherwise a rule decides from the step (a command, script or drive path is `pc`; only web links, or a plain question, is `phone`; unsure is `pc`). Open steps filed before are classified when read, and `needs-owner reclassify` (a dry run, `--apply` writes it) labels them once. The field is in `needs-owner list --json`, the board JSON and `dispatch.py list`, which groups the phone ones first with a count for each. Every session's brief says to state where and never to file a command as a phone step. The format is in docs/WHAT-NEEDS-YOU.md.

## core 1.82.15

- **A release that publishes a file for the first time is no longer refused as unexplained.** The release gap finds the commit the last release was built from by comparing each candidate with the manifest that candidate held, so a later manifest that publishes more no longer drops it to a date guess. A file that only a manifest change made public (it was written earlier, while private) is now explained by that manifest commit, which is listed in the release's changes with its own release note.

## interjector 1.80.23

- **A session that needs the user's own word records it, so the user is told where to answer.** When a session refuses an answer another session relayed because the action needs the user directly (a delete, a credential action, a change to its own instructions), it runs `dispatch.py decisions direct --question ... --reason ...` in the same turn. That adds a `direct` entry to the decisions record (the existing kinds and readers are unchanged): a repeat of the same ask is one entry, the session's next turn does not clear it, and `decisions answered <id>` or an answer in the queue closes it. `list` and the board show open ones under "Needs you" with the session named, and every session's brief now says to file the ask instead of saying "ask me in my session". The format is in docs/DECISIONS.md.

## core 1.82.14, interjector 1.80.22, portal 1.2.1

- **No test run can register, change or remove a real scheduled task, even one that clears its own test markers.** Every installer that registers a Scheduled Task, systemd unit or launchd agent (the agent-jobs schedule, the board server's login task, the elevated runner, the portal installer, and the dispatch timers) now also refuses when a marker that the test scrubbing never clears is set, or when its own script or home sits in a test run's folder. The test suite fails any test that starts such a command, and a scan fails when a new installer has no refusal.

## core 1.82.13, interjector 1.80.21

- **The health check warns early, can raise a budget on a rule you set once, and reviews the start load.** `budget-trend` reports a session kind whose start load and growth per prompt will reach the handoff budget in under 30 prompts before enough sessions have been forced to hand off for `budget-too-soon`, and `budget-near` names a running session a few prompts from its budget. A new setting, `dispatch.budget_auto_raise_cap` (tokens, default 0 = off), lets the pass raise a project's budget by itself up to that cap, at most once a day per project, each change logged as by `auto-rule`; `health-check --undo` puts the previous value back and the rule does not apply an undone value again. Without the setting nothing changes by itself. The pass also reviews what each project's sessions load at start (instruction files, the memory index, the skill list, MCP servers, the newest handoff) with sizes (estimated) and proposed trims, no model call: `health-check --start-load`, and a `start-heavy` finding names the biggest parts.

## core 1.82.12, interjector 1.80.20

- **A GitHub wait set for one run is honoured, a refused owner ask is queued instead of lost, and a folder's repository is looked up once.** The refusal the pacing prints names `GNOMONKIT_GH_PACE_MAX_WAIT`, but the owner-queue helper overwrote it with a third of its own time limit, so setting it changed nothing. It is now passed on as given (the time limit grows to hold it), and `needs-owner` filing may wait a third of 90 s by default. An ask the pace still refuses is saved under the Gnomonkit home, the session is told it is queued, and it is filed on the next `needs-owner` call, by the poll after the cool-down, or at once with `needs-owner flush`; one refused for good is set aside as a `.failed` file and named. The repository `gh repo view` finds for a folder is kept for 15 minutes in a small file shared by every session, so a command no longer spends a paced call on it each time.

## interjector 1.80.19

- **A test run can no longer register, change or remove a real scheduled task, and the health check names a timer task that points at the wrong script.** Installing the health-check, limit-resume, usage-watch or revive timer (a Windows Scheduled Task, a systemd user unit or a launchd agent) is now refused when the process is a test run or its Gnomonkit home is inside the temporary folder; a dry run still works. Before, a test that scrubbed the test-only switch could have the poll register the real task with its temporary folder as home. The health check also reads each timer task's script and reports one that is missing or outside the Gnomonkit home, with the command that registers it again.

## core 1.82.11, interjector 1.80.18

- **Session starts are spread out, and the queue and local models give a burst of them room.** After a usage-limit reset or a lifted stop, orchestrators could start many sessions within a few minutes, so their test suites and local-model loads overlapped. Dispatch now waits until `dispatch.start_gap_seconds` (45) have passed since the machine's last start. The heavy-job queue counts `dispatch.start_reserve_gb` (1) for each session started in the last `dispatch.start_burst_minutes` (10) as memory already spoken for. While `dispatch.start_burst_count` (3) or more sessions started in that window, the local-model calls Gnomonkit ships wait. The starts are logged in `dispatch/starts.jsonl` (times and names only), through a new hook module both plugins carry.
- **A primary keeps its poll when memory runs critically low.** Claude Code stops an idle session's background commands at critically low memory, which ended the orchestrator's poll. Dispatch now starts primaries with Claude Code's own switch for that (`CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1`) while `dispatch.primary_keeps_background_commands` is on (the default). Subs, which run the heavy work, are never started with it.

## core 1.82.10, interjector 1.80.17

- **The memory watch records who grew in a burst.** The watch's history keeps totals per program only, so a sudden burst could not be traced to a test run, a session or a model load afterwards. The watch now writes a burst record (`ram/bursts.jsonl`, printed by `gnomonkit ramwatch bursts`) when an alert goes out, when memory is over a line, when it trims, or when memory jumps `ram.burst_jump_points` (8) points between passes. A record names the biggest programs' biggest processes with their command lines (credentials scrubbed, cut short) and owners (the queue job and the Claude Code session up the parent chain), and on Windows the GPU memory per process, dedicated and shared. Shared GPU memory is system RAM that no process's private bytes show. `watch.jsonl` also keeps the reading from before a trim, since the reading after it hides how high memory went. Four new settings (`ram.burst_*`); the interjector's copy of the preference catalogue carries them too.

## interjector 1.80.16

- **The health check no longer reports routine-check crons that were already deleted, and reports each live one once.** The finding was read from the transcript's past cron creations, so a cron whose id the create's answer did not label could never be matched to its later `CronDelete`, and a later `CronList` that showed no jobs was ignored. A delete now also matches the id in the create's own answer, a failed create holds no timer, a `CronList` answer after the create settles which crons still exist, and identical crons are one finding. A finding with nothing left to remove no longer wakes the orchestrator.

## core 1.82.9

- **The checker's write guard now covers shell commands, and its instructions say a refusal is final.** A checker whose file write was refused could build its test harness with a shell heredoc instead, because the guard only watched the file-edit tools. For a checker, a Bash or PowerShell call that writes (a heredoc, a redirect into a file outside the reviews folder, `tee`, `cp`, `mv`, `rm`, `mkdir`, `touch`, `sed -i`, `git commit` and the like) is now refused too, while reading, searching and running a test are untouched. The checker may keep a harness under `reviews/scratch/` with the Write tool, and its instructions say never to route round a refused write.

## interjector 1.80.14

- **`dispatch.py new-project` starts a project from nothing, and the board has a route for it.** `new-project NAME --task T` makes a folder under the projects root (`git init`, `--repo owner/name` to clone, or `--create-repo` for a new private GitHub repository) and starts its primary through the same code as `spawn`. The folder-trust level, the spawn grant and the session cap are checked before anything is created, so a refusal leaves nothing behind. It never marks a folder trusted and never changes a grant. The board server gains `POST /api/new-project {name, task, repo?, create_repo?}` behind the board token.

## interjector 1.80.13

- **A dispatched sub is told how to meet the editor's "call EnterWorktree first" message.** Claude Code's own guard for a background session refuses a first edit in the shared checkout with a message that says to call EnterWorktree, while dispatch briefs tell every sub never to (it is refused for them). The same message accepts any path inside a linked git worktree, so a worktree made with `git worktree add` satisfies it. The sub brief's Worktrees section and the session-dispatch skill now say so: edit the file by its path in your own worktree.

## core 1.82.8, interjector 1.80.12

- **The built-in web search is the default; `web_search` is an optional second source.** The start-of-session line and the tool description told sessions to use `web_search` first, although the built-in search suits most lookups. They now say the built-in `WebSearch`/`WebFetch` is the default and `web_search` is useful when page text for several results in one call is wanted, or when the built-in search finds nothing. The new `search.order` setting (`builtin-first` by default) set to `web-search-first` restores the earlier wording.

## core 1.82.7, interjector 1.80.11, supply-chain 1.0.9

- **No local model loads on the GPU during play.** Loading a multi-gigabyte model onto the GPU while a game runs can make the game stutter. Every shipped path that asks a local model (the poll's wake digest agent and summary, the dispatch judge, the orchestrator's situation model, the release-review summary) now asks one gate first, which reads the game-mode state the memory watch keeps. While game mode is on, the new `game.local_models` decides: `skip` (the default) makes no call and says why in plain words, `cpu` sends an Ollama-style request with no GPU layers. An external agent command is skipped in both modes, a state that cannot be read or is older than fifteen minutes is no reading and the call goes ahead, and `ramwatch status` says which applies during play. Models already on the GPU are unloaded when game mode switches on (`game.unload_models`, as before).

## core 1.82.6, interjector 1.80.10

- **Game mode follows what the machine is doing, not a launcher window.** A full-screen launcher window could keep it on while nothing was played. It now turns on when one process, the foreground one or one installed in a game library, holds a high share of the GPU (`game.load_gpu_pct`) or the whole CPU (`game.load_cpu_pct`) for `game.load_window_seconds`; browsers and players showing video, local model runtimes and the agents' own tools are skipped (`game.load_ignore`), the load must come from a single process, and the state and `ramwatch status` name it with the reading ("load: examplegame (GPU 78% for 90 s)"). The linger still carries a loading screen's dip. A full-screen window or a launcher's running-game report counts alone only with `game.window_alone_counts` (off by default; the launcher-helper ignore list stays as its fallback), and a machine whose load cannot be read reads as not playing.

## core 1.82.5, interjector 1.80.9

- **The scripted tick stops waking the orchestrator for routine lines.** Session reports no longer wake it on a timer by default: `dispatch.digest_every_minutes` now defaults to 0, so the digest is read at the next real turn (raise it to get the timed wake back; an urgent report still wakes at once). A close-out note that an open issue was named by a merged pull request is housekeeping and stays in the digest, and a work-log line past its check in another project is left to that project's own primary; the orchestrator's own project's lines still wake it.

## core 1.82.4

- **Two guard refusals that were wrong are fixed.** The protected-files guard refused `gnomonkit usage --help` when the interpreter was named by a variable (`"$PY" gnomonkit.py usage --help`), although help requests are meant to go through; a variable now counts as the interpreter there (a `-exec` end still stops it). The branch-delete interlock treated a redirect such as `2>&1` or `>/dev/null` on a `git branch -D` as unreadable and kept the block even when every commit was already on the remote; a plain redirect is now ignored, while a redirect to a variable or glob, or a branch with unpushed commits, still blocks. The refusal for a limit change without `--order` now shows the command form.

## interjector 1.80.8

- **Routine-check timers no longer pass from primary to primary.** A primary that scheduled a recurring cron or self-wake-up to look for news spent a model turn and a phone notification on each empty round, and a handoff carried the instruction to re-create it. A handoff now leaves out any line telling the successor to re-create such a timer, and a primary's brief says routine checks are the scripted poll's job and page answers arrive through the answer queue (one-off timed check-ins stay allowed). The health check reports a primary whose transcript holds a recurring routine-check cron (naming its id and the `CronDelete` command) or a run of routine wake-ups, and the reply check flags a waiting list sent twice with nothing changed. The turn-end nudge no longer suggests "a cron".

## interjector 1.80.6

- **A turn that ends on a decision leaves an owner entry, and held actions raise one ask.** A reply that ends on the "Decision for you" heading, a question and numbered options is recorded once at turn end (stable id from the session and the question, options, recommended marker, phone-answerable), shown by `dispatch.py decisions list` and the board's JSON, cleared when the session's next turn starts, and answered through the existing answer queue as the user's own words for that question only. `decisions hold --until play-ended|file:<path>|time:<when>` records an action held until a condition clears; the scripted poll checks it without a model call and raises one entry when it does. The versioned format is in docs/DECISIONS.md; an app or overlay reads it, nothing app-specific is in the plugin.

## core 1.82.3, interjector 1.80.5

- **Every plugin command hides its console window, and a test keeps it so.** A background service with no console of its own gives each console program it starts a visible window unless the call passes the no-window flag. An audit of every subprocess call in the shipped plugins found twelve more that did not (the lessons search, the effectiveness, cleanup and inventory helpers' git calls, the learned-trigger `gh` call, the secrets wrapper, the private MCP worker start, the timer installer, the dispatch trust and quiet runs, and the orchestrator's model call); each now sets the flag. A source scan in the test suite fails on a new call without it, with a short commented allow-list for calls that read the process table on Linux or macOS or must use the user's own terminal. A guide for authors is in docs/NO-CONSOLE-WINDOWS.md.

## core 1.82.2

- **No console windows from the work listing.** Finding a folder's repository (`git remote -v`) did not hide its console, so a background service with no console of its own opened a visible window for every project on every poll. The call now sets the no-window flag, like the `gh` calls beside it. A test asserts the flag.

## core 1.82.1, interjector 1.80.4

- **Game mode ignores a launcher's helper window.** A game launcher's own helper window (an embedded browser, an overlay) that filled the screen was counted as a full-screen game, so game mode stayed on with no game running. The default `game.fullscreen_ignore` list now names the common launcher helpers, overlays and store clients, and any process whose name ends in `webhelper` is ignored whatever the list holds. A real full-screen game still switches game mode on, and the status line still names the process it counted.

## core 1.82.0, interjector 1.80.3

- **Web search as a tool call.** The core plugin ships an MCP tool, `web_search`, backed by a search API built for agents (first provider: Seltz). One call returns ranked results with the relevant passages or page text, so research takes fewer model turns than search-then-fetch. It is off until you set `search.key_source` (a 1Password reference read with your service account token, a variable, or a file); off, it answers with that step and is not loaded into every request. The key is read when first needed, kept in memory only and never shown; the provider's address is fixed in the code. When search is on, sessions and subagents are told at start to use it first and to fall back to the built-in search. Settings `search.provider`, `search.key_source`, `search.max_results`; guide: docs/WEB-SEARCH.md. The interjector's copy of the preference catalogue carries the new settings.
## core 1.81.3

- **A find that can act on its matches keeps its name pattern checked.** The name-pattern exemption of 1.81.2 applies only to a find with none of `-delete`, `-exec`, `-execdir`, `-ok`, `-okdir`, `-fprint` or `-fls`; with one of those, a protected name in the pattern is refused as before.

## core 1.81.2

- **The grants guard reads free text as text.** The words after `--text`, `--left-over`, `--why` and the like in a `gnomonkit journal` command, and the pattern after `-name`, `-path`, `-regex` and their kin in a read-only `find`, are no longer matched against the protected file names, so a journal entry that mentions the answer queues or the settings no longer costs a refused call. The options that name a folder or file (`--project`, `--from`, `--text-file`, `--cwd`) are still checked. Closing a gap found on the way: a redirection after a `gnomonkit work` command (`work note 7 done > grants.toml`) was read as text and let through; a redirection target is now always checked.

## interjector 1.80.1

- **The journal reminder counts work, not the clock.** The tick's journal check measured hours since midnight (or since the session started), so an idle or paused session was reported as having worked for hours. It now adds up the time each session is seen busy across polls (at most 15 minutes per poll, restarting each day) and skips idle and waiting sessions and sessions of a paused project.

## interjector 1.80.2

- **The scripted poll keeps running.** It ended, and woke the orchestrator, for a single routine report (the digest was keyed by the wall-clock interval, so the first report after a boundary was news at once), for the count of Claude app entries only the owner can archive, and for the digest lines the tick and the drain wrote about work they had already settled. The digest now wakes once its oldest unread report has waited a whole interval (`dispatch.digest_every_minutes`) and again for each further interval it stays unread; the app-entry count is settled by script; lines written by those scripts are shown when the digest is read but never make it wake.

## core 1.81.4

- **An option before the subcommand no longer hides it from the grants guard.** The guard read the word right after `gnomonkit usage` (or `grants`, `trust`, `setup` and the other guarded areas) as the subcommand, and let it through when it was a read-only word such as `--json`, which the area's own parser accepts before the real subcommand. It now reads the first word that is not an option, so `usage --json budget ...` is refused like `usage budget ...`, and `usage --json show` still passes. The command's own caller check was already a second layer; this closes the first.

## core 1.81.1

- **The window guard lets a help-only launch through.** A known window launch whose first argument is `-h` or `help` (or that carries `--help`, `--version`) only prints text, so it is no longer refused, for every launch kind and for words in `game.window_commands`. A real launch is still refused, including one chained after a help call or carrying `-h` as a later value.

## core 1.81.0, interjector 1.80.0

- **Orchestration runs on scripts.** The orchestrator's poll settles routine findings itself and keeps running instead of waking the orchestrator: a session silent in the journal gets the reminder, a heavy job ended from outside goes back in line, a sub idle after its nudge gets one more reminder, and close-out housekeeping is left to the close-out pass (`dispatch.routine_settle`, on). Sessions report routine news with `dispatch.py report` into a digest the orchestrator reads with `dispatch.py digest`; the poll wakes it for the digest once per `dispatch.digest_every_minutes` (60), and only `report --blocked` or `--needs-owner` interrupts. Owner-page answers go word for word to the session that owns the item, and the answered section leaves the page (`answers route-page`, `answers close SECTION --text`). The page drain is one command, `dispatch.py drain`, which the poll runs hourly: its page-store step runs as a small-model step (`dispatch.routine_model`, haiku): a background sub on this machine by default, or a headless run here or on `dispatch.routine_host` (`dispatch.routine_runner`), never in the orchestrator. The wake digest's local agent is on by default (`auto`: `ask-local` when it is installed) and also heads the report digest with one line. An orchestrating primary hands off at `context.orchestrator_budget` (150k), and its handoff moves standing sections into a file it reads when needed. `gnomonkit usage breakdown` (reads only) shows where the use went per project, session role and wake source, with turns, cache-read share and average context; the grants guard lets exactly that subcommand through as a read, and every limit-changing usage subcommand stays refused. Guide: docs/SCRIPTED-ORCHESTRATION.md.

## core 1.80.0, interjector 1.79.0, portal 1.2.0

- **What was accomplished, and when.** `gnomonkit journal accomplished` lists the major things completed, newest first, by day and project, each with its time, one plain sentence and a link. It is built from what is already recorded (finished tasks and merges in the journal, work items closed in the last 14 days), and "major" is a rule: a task or merge that names a work item, or a closed work item, with your own steps marked. Routine work is one count per project. The board shows the last three days as Done, and the portal's Work tab shows it under Accomplished.

## core 1.79.0, portal 1.1.0

- **The portal's Work tab is a task list.** Each work item shows who has the ball (you, for an owner step; a session, for a claim; or nobody), and filter chips narrow it to what needs you, what is in progress, what is stuck (a stale claim, or blocked with nobody on it) and what was done in the last 7 days. Above the list, the orchestrator's work log shows every project's open lines, those past their check first. Core's work summary now keeps an owner-step flag per item and 14 days of closed items, so the page still reads only local files and never calls GitHub.

## core 1.78.0, interjector 1.78.0

- **The orchestrator keeps a work log.** `gnomonkit orch add|list|note|close|due|import` records one line per thread a project's primary owes something on: what it is, who has the ball, when to look again, a link, and on close the proof. The dispatch tick reports each line past its check once, a primary's handoff brief points at the log (counts and the command, never a copy of the lines), the turn-end nudge names overdue lines, and every primary's brief says to keep it. A sub-session is refused `orch add`. `orch import` reads a hand-kept Markdown table. Guide: docs/ORCH-LOG.md.

## core 1.77.1, interjector 1.77.1

- **Grants can be given to an assistant runtime.** The orchestration grants now support the agent name `assistant` beside `claude`: an assistant runtime that asks `gnomonkit grants check --agent assistant` before it starts or messages a session is allowed by a grant with `agents = ["assistant"]` and refused without one, where it used to be refused as "not supported yet" whatever the file said. A grant for one agent never covers the other, the default grant (no grants file yet) is for `claude` only, and the orchestrator's order route still adds grants for `claude` only. `grants list` no longer marks `assistant` as ignored. A refusal for the assistant names a grant and a `grants add ... --agents assistant` line for it (the `/**` and whole-root alternatives too), so adding what it names is never a `claude` grant that leaves the assistant refused. The board's grant form has an agents field, and its grant list says whose a grant is when it is not `claude`'s. Any other agent name is still accepted in the file and refused.

## core 1.77.0, interjector 1.77.0

- **One-tap fixes for the folder permissions monitor.** Each finding on the served board now carries the fix as a button, each an owner switch on the board's existing path (POST with the board's token, core's command with `--from-board`, refused to sessions): **Add <owner> to trusted owners** (new: `gnomonkit trust owner-add --root DIR --owner NAME`, which adds the origin's owner to a trusted root's owners, logged in the switch log with Undo; it trusts nothing itself, Trust now or `auto` does that under the wider level, which also covers the project's worktrees), **Trust now** where the project qualifies already, **Add the grant** (the existing grants form, filled in with the orchestrator project and the missing actions), and **Ignore** (`trust ignore`, with `--undo`). The monitor's own text names the board button first. The file page (`board` without `--serve`) shows no buttons.

## core 1.76.1, interjector 1.76.1

- **The sign-in recovery skips paused projects, and a moved end date leaves no old item open.** A signed-out session of a project in `paused_projects` is listed as skipped with the reason and never woken, as in every other poll pass. When the sign-in end date moves while its owner item is open, that item is closed before the new one is filed; one that cannot be closed now is retried every pass. A signed-out `claude auth status` answer is read even when the command exits non-zero, and transcript times with a `+00:00` offset are read.

## core 1.76.0, interjector 1.76.0

- **The Claude sign-in never lapses unannounced.** A Claude.ai login has a hard time limit; past it every session's next turn fails ("Login reached its time limit"), Remote Control drops, and an unattended fleet sits stopped until someone signs in again, with nothing to say so. Claude Code's own warning only shows when a session is started by hand. Now the orchestrator's scripted poll asks Claude Code when the sign-in can end (`claude auth status`; on an older Claude Code it reads that one date from the credentials file and nothing else) and, from `dispatch.login_warn_days` (7) before the earlier end date, warns every day with the date in local time and numbered sign-in steps (`/login` in any session, `claude auth login` in a terminal, what to do from the phone), files one owner item and runs your alert command; from `dispatch.login_urgent_days` (2) it is urgent and at the very top of the board. If it lapses anyway the lapse is recorded, the poll holds every wake (nobody could act on one) and stays up, and once you sign in again it wakes the orchestrator with how long things were down and the sessions still signed out. The orchestrator sends each one message (`dispatch.py login-recover`; never a restart), and the poll then reports what the transcripts show: messages delivered, sessions verified awake, ones with no answer yet (broken, daily) and ones still signed out. `gnomonkit login status` shows the days left, the dates and any session that looks signed out. With an API key, a long-lived token or a cloud provider it says not applicable. `dispatch.login_watch = false` turns it off.

## core 1.75.1, interjector 1.75.1

- **The folder permissions monitor's review fixes** (stale work lists, ages kept across a missed pass, the reused scan, moved folders, `trust ignore` on a worktree) ship under their own number; the entry below describes them.

## core 1.75.0, interjector 1.75.0

- **A folder permissions monitor keeps every stuck project in front of you until it is fixed.** A project where no session could start because a permission was missing used to be found once, when a start was refused, and could then sit unnoticed for days. `gnomonkit trust monitor` now checks every project the dispatcher knows (its records, the orchestrator project, and every repository under the `trusted` and `per-project` folder-trust roots and the projects root, so a project nobody could ever start in is found too): Claude Code's folder trust, whether the project's folder-trust level covers it and why not (the origin's owner not in the root's owners, no remote, no root, `never`), and the spawn, message and stop grants from the orchestrator project. A worktree is grouped under its project. What waits behind a gap comes from local files only, with no GitHub call: open work items in core's work cache and sessions dispatch started there in the last week that have not finished. A gap with work behind it is rated **broken**, and the orchestrator's poll reports it again every day it stays open, with its age in days; a gap with nothing behind it, a `never` level, and a project trusted by hand whose level does not cover it are informational and reported once; a gap that is fixed is reported once as cleared. Each finding names the fix that needs the least from you: Trust now on the board where that would trust it, otherwise the single command and the folder to run it in. The board shows the findings at the top (broken first, informational folded), `health-check --status` and `/health.json` carry them, and `/health.json`'s `ok` is false while one is broken. A folder you leave untrusted on purpose (a third-party checkout, an SDK) you mark once with `gnomonkit trust ignore <folder>`, your switch (the word shown at a terminal or the board's token; refused to sessions, and the guard keeps agents out of its file). The monitor itself only reads: it never changes trust, grants or settings. `dispatch.trust_monitor` (on by default) turns the poll's check off; `spawn --dry-run`'s "NOT accepted" line, the trust refusal, the primaries' briefs, onboarding and `setup security` name the monitor and the ignore mark. `trust monitor` exits 0 when nothing blocks a known project, 1 on a broken finding and 3 when there are only informational ones. A work list older than three days counts no items and says "work unknown" (the project stays broken rather than looking idle), a missing work list is named in the summary, a project that drops out of one pass keeps its age for two weeks instead of starting again at day 1, a folder an unfinished session record points at that no longer exists is its own broken finding, the folder scan is reused for up to an hour, and each pass records how long it took. `trust ignore` on a worktree marks its project and says which other known projects the mark covers.

## core 1.74.1

- **The update notice never hides an attention item silently.** Items that need your attention are all shown when they fit ten printed lines; otherwise a line says how many more need attention and where to read them. The notice is capped by printed lines, not notes, since notes wrap.
- **Notes can be for one system.** A release note may carry `Release-OS: windows|macos|linux`; elsewhere it is neither shown nor counted. The hidden-desktop note is Windows only.
- `notices.whats_new` is in the settings table of docs/PROFILES.md.

## core 1.74.0, interjector 1.74.0, supply-chain 1.0.8

- **An update tells you what is new, once.** The first session start after a Gnomonkit plugin update shows one short notice: the old and new versions, the notes that need attention first (a behaviour change, a new refusal, a step to take), then the rest grouped by release, at most 8 notes with `gnomonkit whats-new` for the full list (`--all`, `--since <version>`, `--attention`, `--json`). It is shown once per user per version across every project and session: the versions are recorded in `~/.gnomonkit/whats-new/seen.json` under an exclusive lock file before anything is printed, so two sessions starting together show it once, and an older install in another project says nothing. A fresh install records and shows nothing; a user who had Gnomonkit before this notice existed gets the notes since the newest older version a recent session recorded. Dispatched sub-sessions, cloud sessions and non-interactive runs (`claude -p`, the Agent SDK) neither show nor record it, compaction and `/clear` never show it, internal changes are only counted (`whats-new --all` lists them), a capped notice keeps three lines for the newest notes that are not attention items, the notes are framed as information rather than instructions, and it says that sessions already open keep the old version until `/reload-plugins` (or reopening the tab in VS Code). When a release adds a setting that needs the user's choice and the user has not set it, the agent is asked to put that question to them the way onboarding does, filtered to the operating systems the release names, and to save the answers with `profile set` only once the user answers. A question still unanswered is asked once more at a later session start and listed by `gnomonkit whats-new` until it is answered. This release asks Windows users about `queue.hidden_desktop`. The new setting `notices.whats_new` (all, attention, off; in the profile schema and the preference catalogue) turns it down or off; off still records. `GNOMONKIT_WHATS_NEW=off` silences it for one environment.
- **Release notes ship inside the core plugin.** Each version bump adds `plugins/core/whats-new/<versions>.json`, written from the commit's own trailers by `scripts/release_notes.py add --message-file <msg>`: the `Release-Note:`, and the new optional `Release-Attention: behaviour-change | new-refusal | action-needed` and `Release-Ask: <setting> [windows|macos|linux]`. `trailer_check.py` (commit-msg hook and CI) refuses a commit that changes a plugin's version without a matching notes file and names the command; the subject must name exactly the versions bumped, a `Release-Ask` must name a profile setting, and an edit to `plugin.json` that keeps the version needs nothing; on a branch without `release_notes.py` that part is skipped. The notes since the last public release are seeded in one file, rewritten for users and with attention items re-audited by hand (`scripts/release_notes_seed.json`); internal and duplicate ones are marked maintenance. `scripts/release_notes.py` is published with the other gates.
- **An interrupted setup resumes.** `gnomonkit setup progress <step>` records each finished onboarding step (disclaimer, defaults, memory, advanced, launcher); the next fresh session start offers to carry on from the next step, even once the profile exists (twice, then one line), `setup status` says where it stopped, and the onboarding skill records each step. `setup status` and `setup remote` refuse a value they do not take.
- **Every setting has a place in onboarding.** `gnomonkit setup coverage` lists every preference-catalogue key, profile key and structured store as asked, asked in a terminal, advanced (works at its default), environment, recorded or not read yet, and which releases ask it after an update; docs/PREFERENCES.md carries the same table, written by `scripts/onboarding_coverage.py`, and a test keeps it current and refuses a setting with no place.
- **No Python says so.** Every hook command in core, the interjector and supply-chain now checks for the interpreter it picked: without Python 3 it writes one line to stderr saying the hooks are off and how to fix it, and exits 1, a non-blocking hook error Claude Code shows on every event, instead of an exit 127 that said only "command not found". It never exits 2, which would block the call.
- **Onboarding skill and guide.** The skill says where Windows, macOS and Linux and the terminal, IDE extensions and phone differ, what to do when the profile cannot be read, when there is no network and when Python is missing, and how to ask the questions an update brings. The getting-started guide documents the what-is-new notice, resuming, coverage and the failure cases. A scripted fresh-user walkthrough (`tests/onboarding_walkthrough.py`) runs the whole first run in a scratch home with the network pointed at a closed port and checks that every `gnomonkit <command>` the docs name exists.

## core 1.73.0, interjector 1.73.0

- **Windows that agents open run on their own hidden desktop, never on your screen.** On Windows the heavy-job queue now starts its jobs on a desktop of their own (`GnomonkitAgents`, a second desktop in your window station, created when a job needs it and never switched to). A program started there opens its windows there, and so do the programs it starts, so an app run, a game-engine run, an emulator or a headed browser can run at any time, during a game included, without being seen, taking focus or reading your keyboard and mouse. `queue.hidden_desktop` picks which jobs go there: `all` (the default; console jobs run there unchanged and their output still comes back), `window` (only jobs that show a window) or `off` (as before). A job that truly needs your screen says so with `queue run --screen`.
- **Each job runs in a job object of its own.** It starts suspended and goes into the object before it runs, so its process tree is exactly the object's members: a process ID that one of your programs reused is never taken for the job's, and ending a job ends its tree and nothing else. The tree is ended when the run is interrupted (Ctrl-C, a shell call's time limit) or fails, and when the queue process dies. That is a change: a long build started in a foreground `queue run` used to keep running after the shell call that started it timed out, and now ends with it (a job placed plain or on the screen still keeps running as before); a daemon a job leaves after a normal exit keeps running. Only the job's standard input, output and error are inherited. Where a job object cannot hold a job (an outer job that does not allow nesting, a hardened host), the queue finds out once per process, or at a job's start, and records it (a failed start is probed again at once and recorded only when it fails again, so one passing failure does not hold window jobs until a reset; a program created suspended for a check that cannot be ended is tried again and said): a job with no window then runs as before, not contained, and its log line says so; window jobs wait. The queue never becomes unable to run console jobs for it.
- **Verify or hold.** After the start the queue reads the desktop of the job's main thread where it can and watches your desktop for the whole run. If the hidden desktop cannot be created or started on, the job is not run on your screen: the failure is recorded, the job goes back in line, and window jobs wait (stepping aside so other jobs still start) with a line naming why until `gnomonkit queue desktop reset`. A failed start counts against the desktop only when the same command starts without it: it is tried once more off the desktop, created suspended so none of it runs, and ended at once. A start that fails that way too (a program or folder that does not exist, a folder given as the program, access denied, a command line too long, blocked by policy, low memory) fails that job only, with 127 as before, and the desktop keeps working. While the desktop cannot be used, a job with no window runs on your desktop with no console window and its first window hidden, kept watched, and its log entry says so. That does not stop a window: a program that shows its own window still shows it on your screen, where it can take focus until the watch ends it within half a second; that is the cost of the default `all` for a window job the command table missed. Only `--screen` puts a window job on your screen. Until the live proof has passed, a reading of the job's thread on another desktop never ends a job by itself: a window job is stopped before it shows and waits, and the desktop is recorded as not verified. If a window of the job shows on your screen anyway, its process tree is ended within half a second and the job is logged as failed and not run again by itself. A command that hands a link or document to a program already running (`start https://...`, `explorer`) cannot be kept off the screen by the desktop: it runs as a `--screen` job, held during play.
- **Game mode no longer holds jobs that run on the hidden desktop**, only their share of memory (`game.memory_share_pct`). Where there is no hidden desktop, window jobs follow game mode as before: on Linux they run under a virtual display (`xvfb-run -a`) when it is installed; without it, and on macOS, they wait during play and the queue says so.
- **Window launches are recognised without `--window`.** A launch table names commands that open a window (a game-engine run without its no-window flag, `flutter run` or `flutter drive` to a desktop device, browser automation in a headed mode, an emulator start, an Electron or Tauri app run), each with the flags that make it run without one; it matches the program each command starts, through runners such as `npx`, `sudo`, `timeout`, `cmd /c` and a quoted path with spaces, and never text inside quotes, a here-document or a commit message; `--version`, `--help` and similar forms are not window launches. A project adds its own with a recipe in `.claude/gnomonkit-hidden-runs.json` that has only a `match`.
- **`gnomonkit queue desktop`** lists the windows and the queue's jobs on the hidden desktop (`status`), asks its windows to close (`dismiss`, `--force` ends what stays open), saves a PNG of each window there (`capture`; a GPU-drawn window can come out black, and the line says to use the app's own screenshot route), puts it on the screen for a few seconds and switches back (`show --switch`, never without the flag, at most 30 seconds, refused while you play, with a helper that switches back if the run is killed: it is started through a starter that has exited before the switch and leaves the job object the run is in, so a kill of the run's process tree or job does not reach it, and the screen is not switched when that cannot be done) and clears a recorded failure (`reset`).
- **A window job's command sees `GNOMONKIT_QUEUE_WINDOW=1`**, so a project's launcher can tell it runs as a queue window job.
- **The game-mode window guard** now also refuses, on Windows at any time while the hidden desktop is in use, a window-opening command started outside the queue, and names `queue run --window` as the route. The words in `game.window_commands` count only where they launch something: a flag such as `--headed` as an argument of its own (`--headed=false` is not), any other entry such as `Start-Process` or `npm run dev` only as the leading words of the command a program or a runner before it starts (`npx`, `env`, `sudo`, `xargs`, `npm run`, `python -m`, `cmd /c`, inside a PowerShell `ForEach-Object { }` block), and none of them in a command that only searches, documents or prints text (`grep -rn Start-Process`, `git log -S Start-Process`, `Get-Help Start-Process`, `echo`).
- The dispatch brief's "Heavy jobs" section, QUEUE.md and RAM.md describe the hidden desktop. The live proof (`scripts/prove_hidden_desktop.py`) checks a plain window, a console job, start failures, containment and the switch-back helper without switching the screen.

## interjector 1.72.3

- **A primary's handoff leaves no sub without a parent.** A primary that handed itself off (`handoff --retire <its own id>`) was stopped, together with the process running the handoff, before its subs were moved, so they stayed recorded under the retired session, were never told, and the health check listed them as `orphan-sub`. The subs and orchestrated primaries are now moved and told right after the successor starts and before the retired session is stopped. A primary's handoff (plain or `--auto`) also takes every running sub of the project still recorded under a primary an earlier handoff retired, `spawn --role primary --replace` now does the same for the primaries it replaces (its output and the new primary's brief list who was told), and a sub started from a retired primary, or replacing a sub of one, reports to the project's primary now and its brief says so. A sub's note now goes through the message grant like every other note: a sub the grant refuses, one with no session id yet and one not running still moves to the successor but gets no note, the output and the successor's brief list it with why, and its record is marked so the health check keeps reporting it until it reports done. A sub under a retired primary that still runs stays with it, a sub is only handed to a primary that runs, the who-will-be-told pre-check writes nothing to the audit log (only notes really sent are checked and logged), a sub that reported done in the meantime gets no note, and when the retired session cannot be stopped the output warns that its subs were already handed over. The `orphan-sub` finding names the project's primary now to hand the sub to (or says none runs), and a successor counts on past the highest `main-v<N>` the project's primaries had, so it never takes another primary's title.

## core 1.72.2, interjector 1.72.2

- **The CI-runner guard recognises an allowed project from a POSIX shell's drive path.** When the shell reported its working folder as a Git Bash drive path (`/c/...`), the guard read it as a folder named `c` on the current drive, so an allowed project's workflow start or re-run was refused and the refusal named a doubled drive. Git Bash (`/c/x`), Cygwin (`/cygdrive/c/x`) and WSL (`/mnt/c/x`) drive paths, forward and back slashes, a trailing slash and the drive letter's case now all read as the same Windows folder before the allow list is matched, through the shared path helper the grants guard uses (which now also reads the WSL form). A project not on the list is still refused from every form, a worktree still counts as the project it was made from, and the refusal names the folder the way Windows writes it. On a host that is not Windows, POSIX paths are left as they are. The sync guard, the game-mode guard, the destructive-command interlock's branch check and the dispatched-session worktree guard read the hook's working folder through the same helper.

## core 1.72.1, interjector 1.72.1

- **A merge is no longer starved by other sessions' GitHub calls, and the wait setting is honoured.** `dispatch.py merge` is now a priority call in the GitHub pace every session on the machine shares: it waits its turn for up to `GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT` seconds, else `[github] pace_priority_max_wait` in the profile (default 600, longer than the longest cool-down), and while it waits, other sessions' routine calls (list, poll, reconcile) leave the next token to it. Every call still takes its token from the same bucket, so the total rate does not rise; a merge that dies leaves a mark that lapses a few seconds after the wait it announced. The longest wait for a routine call, `GNOMONKIT_GH_PACE_MAX_WAIT`, is now also read from `[github] pace_max_wait` in the profile (default 90), and dispatch's `gh` wrapper no longer cuts it to the 15 s time limit gh itself runs under; a caller's own shorter time limit is still kept. A refusal now says how long the call would have had to wait in all, names the setting to raise for one run, and names the command by its script's file name and first subcommand words (never an interpreter or folder path, and never free text such as a `--body` or a title), and still says not to loop. The notes `merge` prints after a merge (open items the pull request names) are routine reads. A mark that expires further ahead than any real wait is dropped, and marks never reserve the whole bucket, so a stale mark cannot hold routine calls back; waiting merges the bucket cannot cover (always, at `GNOMONKIT_GH_PACE_BURST=1`) hold routine calls back by time instead, so a merge goes first at every burst size. The two settings are in the preference catalogue.

## core 1.72.0, interjector 1.72.0

- **The guard block log records what was refused.** Each refusal in the block log now also carries a short `summary` of the refused call: the tool, and for a shell call (Bash, PowerShell) its command line, for any other call its target path or name (a file path, a message's addressee). Only refusals of a tool call carry one; a refused prompt or dispatch command does not, so a prompt's text never reaches the log. The summary is scrubbed with the same credential masking the project uses for its other logs, then a value named like a secret (`NAME_PASS=...`, an `*_key <value>` argument) and a run of 20 or more characters mixing upper case, lower case and digits (slashes allowed) are hidden, then quoted strings and unbroken runs of 40 or more token characters are replaced (`[literal]`, `[long literal]`), whitespace is collapsed and the whole is capped at 160 characters. When scrubbing cannot run, no summary is written rather than the raw text. When a rule keeps blocking, the line in `dispatch.py list` and the health check's local text report (`health-check --status`) end with its three most recent summaries, newest first, so a reader sees at once whether it is one call retried or different calls that should have gone through. Summaries stay in the local log and those two local reports: they are not put in a health finding, `health.json`, the board, the app's JSON or a session wake-up. Rows written before the field existed load and report as before. Nothing changes in what is refused.

## core 1.71.1

- **The ordinary ways an agent could read the board server's token through its folder are refused.** The grants guard already refused reading, writing or deleting the token file by name. Now it also refuses a shell command line that names the token's folder (`interjector/`) or runs in it, a `cd` into it earlier in the line included, unless every program in the line only moves to, lists or measures a folder (`cd`, `ls`, `dir`, `du`, `stat`, `mkdir`, `Get-ChildItem` and a few more); so `cd <folder> && python -c ...`, `ls <folder> | xargs cat` and `Get-ChildItem <folder> | Get-Content` are refused. From the folders above it (the Gnomonkit home, the home folder, a drive root) only a recursive content search with no filter that spares the token is refused: the Grep tool, a Glob that matches the token, `grep -r`, `rg`, `git grep`, `findstr /s`, `Get-ChildItem -Recurse` piped to a reader, also as `.exe` or behind `env`, `command` or `nice`. A file filter that cannot match the token (a Grep `type` or `glob` such as `*.py`, `rg -t`/`-g`, `grep --include`, `-Filter`) lets the search through, and anything else that names a folder above it (`git -C ~ status`, `make -C ~`, `python x.py ~`, `df`, `find ~ -name '*.py'`) goes through as before. The refusal says how to narrow a search. This is a text-matching guard: a path the command text does not show (built at run time, behind `$(...)`, in a variable or a script) is not followed; keeping the token out of a plain file is a follow-up (#700). New tests also prove that deleting the token with `rm`, `del` or `Remove-Item` is refused.

## core 1.71.0, interjector 1.71.0

- **The session list can reach empty, and a handoff keeps the primary's model.** `dispatch.py archive --all` now also lists the sessions no record names and ends with `Kept (N), by reason:`, one line per reason with a count and what clears it. `archive --unrecorded --apply` removes ended background sessions no record names (dispatch did not start them, or their record is gone) that have been quiet for a day and whose folder is provably empty of work or gone. Archive never runs git or anything else in a session's folder, so nothing the folder names can run: it reads files only, and a git checkout at or above the folder, a repository below it, a change within the day, a worktree labelled for the session, a link or junction (never followed), more than 20000 entries or 20 seconds of reading, or a folder it cannot read keeps the session; a folder counts as removed only when the lookup says it does not exist and the folder above it lists other entries, not it, and is not a mount point, under the same checks as the rest; the tick never does. A record whose session already left the list is closed in place once it finished at least 10 minutes ago and left no work, an empty session list closes nothing, a closed record whose session is listed again is reopened, and an archived record is no longer listed on every run. When `claude rm` refuses a session while another ended row of the same session id stands (no process, no record of its own, the grants allow it), archive removes that row first, transcript copied, and tries once more. A superseded primary kept for its unfinished work is still marked retired (`retired_by: superseded`). Never touched: a session that runs, a project's newest primary, or one with unfinished work.
- `handoff --retire <primary>` starts the successor on the model the retiring primary runs on (its transcript's last reply, so a `/model` switch counts, else the model its record says it started on) unless `--model` names one or `dispatch.primary_model` is set. Every start records its model and effort. core: `gnomonkit profile set dispatch.primary_model=<alias or id>` sets it, checked the way dispatch checks a model.

## core 1.70.3, interjector 1.70.5

- **A refusal the guard should make no longer reads as a guard bug.** A message to a session that is no longer running (rule `unlisted-address`) and a dispatch call whose caller cannot be identified (rule `dispatch-unidentified`) are the grants guard working as designed, and their refusals already name the way out. They stay in the block log, but repeats of them no longer raise the "guard is blocking, probably a guard bug" line in `dispatch.py list` or the health check's "a guard that keeps blocking is probably a bug" finding. Every other rule, of the grants guard included, still alerts as before.

## core 1.70.0, interjector 1.70.3

- **Jobs can name a shared resource, so two that collide never run together.** `gnomonkit queue run --needs TAG` (repeatable, on `acquire` too), for example `--needs port:9999` or `--needs emulator`, names something beyond memory the job uses: a fixed local port, one emulator, one device, one desktop app instance. A tag is an opaque string, case-folded with inner spaces collapsed; an empty tag, one over 80 characters or one with a control character is refused. A job does not start while a running job holds a tag it names; its wait message and `queue list` say which tag and which job holds it (`list --json`: `held_by`), and the holder's row says what it holds. A tag-blocked job steps aside, so jobs behind it with no tag in common start when a slot and memory allow, while a later job never takes a tag a job ahead of it wants, so a job naming several tags is not starved by jobs naming one of them. A holder that is lost or whose lease runs out frees its tags with its slot. Job records written before tags load as before and hold none; the log and a rerun keep a job's tags. The brief every dispatched session gets mentions `--needs` in one line.

## core 1.69.5 and interjector 1.70.2

- **A refused call that lost its parent process says why and what to do.** A command a session ran under `timeout`, in the background or as a loop script has no Claude ancestor the guard can follow, so the grants check could not tell which session asked and refused it with a bare "a session in ?" line; sessions retried the same wrapped command every few minutes. The refusal now names the cause (wrapped, backgrounded or looping call) and the way out (run it as an ordinary foreground call; to retry later, let `poll` wake the session). The caller is still refused, because nothing ties it to a session. The block log gives every unidentified caller its own rule, `dispatch-unidentified`, apart from a real missing grant. The same sentence now also shows in the owner-only commands that refuse an unidentified caller.
- **A message to a session that is no longer running is not called a grant problem.** The refusal for an address no running session matches (one that ended, was archived or replaced, or was mistyped) used to end with the grant instructions. It now says the session is not running, asks the sender not to retry or ask for a grant, and names where the result goes instead: the work item, or the project's running primary with `say`.

## interjector 1.70.1

- **The board server follows plugin updates and ends with its task.** `board --serve` now runs a supervisor that keeps the real server (its `--worker` child) on the installed version: after an update it restarts the server from the installed folder by itself, so a token rewrite no longer leaves an old server refusing every caller. The server runs in a kill-on-close job object (Windows) or its own process group (elsewhere), so ending the scheduled task ends the server and frees the port, and a server an earlier start left running is ended before the new one starts. A refused request (HTTP 401) now names the server's version and the route, and `board --serve --check` says "the board server is running an older version; restart it" when the server is older than the installed plugin.

## core 1.69.4

- **The memory watch stops blaming virtual machines for memory they do not hold, and its slow driver scan is bounded.** `ramwatch diagnose` names a virtual machine only when running machines are a material share of the unheld remainder, names the kernel pool and its top tag's kind when that is the larger share, and otherwise says the remainder is unexplained. The daily "over a line with no trim" alert now needs a physical-memory line to be over, since a trim cannot lower commit. The pool-tag driver scan reads files in chunks, spends a bounded time per pass and resumes where it stopped, and an empty result is tried again after six hours.

## core 1.69.3

- **Every guard that protects a secret or an irreversible action now fails closed.** When the hooks runner cannot load a guard, or the guard crashes, a coarse text check of the call's tool input stands in: the grants guard and the sync guard (as before), plus the destructive-command interlock and the checker guard. The guards that only save cost or a window (heredoc, CI runner, 1Password prompt, game mode) keep failing open, and `dispatch.py` states the reason for each.
- **An unexpected exit code is handled like a crash.** A guard that exits with a code other than allow (0) or block (2), such as a bare `exit 1` from an error path, used to count as allow. It now takes the same fail-closed path: a call naming what the guard protects is blocked, any other call runs.
- **One list of protected names.** The grants guard and its stand-in both read `hooks/guard_names.py` (the protected files, the `gnomonkit` areas, the board token, the sync folder), so they cannot drift; a test checks that they agree.
- **The stand-in reads the tool input only.** A protected path in the working-folder field, or any other payload field, no longer blocks every call while a guard is broken.
- **A missing list file blocks nothing ordinary.** If `guard_names.py` itself cannot be read, the grants stand-in falls back on a short built-in list and the sync stand-in on its own literal, so ordinary calls still run and the protected ones are still blocked.
- **The interlock and the checker guard fail closed on their own error paths.** A payload that is not readable JSON (cut short, or bytes the console cannot decode) is matched as raw text: an irreversible command in it is blocked, and the checker guard refuses it when its agent type names a checker. A checker's refusal stays a refusal when the block log cannot be written. The checker stand-in reads the agent type as the guard does and accepts only the real reviews folder.
- **What still fails open.** If `dispatch.py` itself cannot be opened or compiled, or the whole hook event runs past its timeout, Claude Code treats the hook as non-blocking and every guard is open for that call.

## interjector 1.70.0

- **A session whose heavy job ended is asked to carry on, and the idle nudge obeys the start rules.** The tick now runs the start pass with event `job-finished` for each dispatched session whose heavy-queue job ended (a minute to an hour ago) and that has been idle since: with no other job of its own in line it gets one "your heavy job ended" brief, by keep-working's route (`start-pass --event job-finished [--session ID]` runs it now). Keep-working's nudge now runs the pass with event `timer`, so a usage stop, a paused project, a project at its ceiling or a rule of the user's leaves the session, and the decision is recorded like a restart's. Neither prompts a session revive or limit-resume resumed in the last half hour. New default rules: `job-finished-resumes` and `timer-nudges`.

## core 1.69.1

- **An agent job whose input prints a non-ASCII character no longer fails on Windows.** The input command ran with its output piped, so a Python child wrote in the Windows ANSI code page and crashed on a character such as an arrow. Input commands now run with UTF-8 input and output (`PYTHONIOENCODING` and `PYTHONUTF8`), the `gnomonkit` command writes UTF-8 whenever its output is a pipe or file, and the install and uninstall helpers decode their child output without failing.

## core 1.69.0

- **An owner's correction supersedes older copies of the same lesson.** When the owner rewords a lesson (`lessons reword`), the old wording is kept and every older lesson on the same subject (content-word overlap of the shorter text of at least 0.6 with at least 5 shared words) stops being injected in the same run, recorded as "superseded by the owner's correction of DATE (L<id>)". A lesson with newer evidence than the correction, and one the owner reworded themselves, is left alone.
- **Owner-only claims and restated refusals need the owner's dated quote.** A lesson that says an action is owner-only, or restates a tool's refusal or an agent's note as a step for the owner, is refused by `lessons add`, `reword` and `import`, and not injected if already in the register, unless it carries `(owner, YYYY-MM-DD: "their words")`. Steps that need the owner's own hands or accounts and file-permission facts pass. Withheld lessons are listed by id with the reason at session start and in `lessons list`. The session-close skill tells the agent the same rule.
- **Every injected lesson shows the date of its newest evidence**, and a lesson learned in a session the owner was correcting is marked (`lessons add --corrected`, `--evidence DATE`). Session start, each prompt, and each file edit render it, and the footer says the owner's later words outrank any lesson. A lesson with no date shows no empty field.

## core 1.68.8

- **A commit that changes a published file must carry its release trailers.** The release changelog is built from the `Origin:` and `Release-Note:` trailers, but nothing checked them. `scripts/trailer_check.py` now refuses, in the commit-msg hook (re-run `python scripts/install_hooks.py` to pick it up) and in the gates workflow, a commit that touches a path the public manifest publishes without both trailers, or with an origin that is not `owner item [#N]`, `maintenance` or `third-party review [(who)]`. Commits that touch nothing published, and pull requests opened by a bot account (such as dependabot), need none; where there is no manifest the check does nothing.

## core 1.68.7 and interjector 1.69.2

- **Docs say what the code does.** The security policy (one text in every plugin) no longer says each plugin has blocking hooks; the portal has none. The CI-runner guard's wording says the owner answers a runner request on the board (Switches: CI runners) or in a terminal. The usage watch's notes say they are written without a message grant, and its ceilings are set on the board or in a terminal. The owner-switch doc names the sync overlay as the one command-only route, and the old usage-allocation design is marked as a dated record. New test for `sync overlay clear`.

## core 1.68.6

- **The trust and blocks status lines name the board form.** `trust status`, `setup security` and `blocks list` no longer end on a terminal-only sentence: they say to press Trust now (Switches: folder trust) or use the guard switches (Switches: guard switches) on the board, with the command as the other way.
- The refusal-text test reads a refusal built over several statements (`+=`, `.format`, `%`) as one text, no longer lets a route word inside a condition vouch for the text, and holds only whole texts, each with a reason, in its allowlist.

## core 1.68.5 and interjector 1.69.1

- **The plan meter follows a plan change mid-window.** A bigger plan keeps the 7-day window's reset time and lowers its percent, but the meter held the highest percent seen in a window, so it stayed at the old plan's figure until the reset. Lower readings that keep coming for 20 minutes (at least three), with none agreeing with the held figure in between, now replace it; one or two old readings still can't lower it, and a session still showing the old plan's figure can't bring it back.
- **An untrusted reading stops nothing.** While readings sit 5 or more points under the held figure (and for 20 minutes after the last one), or while the 7-day percent has not moved across 6 hours with 3 hours or more of use in them, the reading is marked untrusted. `gnomonkit usage show` and the board say so and why. The usage watch sends no warning or stop order on it; when it would have, it asks the orchestrator's primary to check the plan's usage page with the owner. Stop enforcement, the start pass, limit-resume, the job queue's plan ceiling and usage holds ignore it.

## interjector 1.69.0

- **The health check sees a server left on old code.** The board server records its process and the interjector version it was loaded from while it runs (`dispatch/servers/board.json`). The session health check now reports `server-outdated` (an alert) when that server still runs and its version is not the installed one, with how to restart it, so a plugin update whose new routes never went live no longer goes unnoticed. A record whose process is gone, or whose pid now belongs to another process, is dropped.
- The test suite no longer registers the machine's real health-check timer: a test's poll could point the scheduled task at the test's temporary folder.

## core 1.68.4

- **A read-only listing over ssh with a home glob is no longer refused.** The grants guard read `~/*/` in ssh's remote command as this machine's home, where a wildcard can reach the protected trust record, so a remote listing or read with another command in the same line (`ssh host 'ls ~/*/ | head; uname -a'`) was refused. In a remote command, a lister may now name a wildcard path under the home when no segment is a literal dot-name and no protected name appears. Destructive remote commands (`rm`, `mv`, `dd` and the like), redirects, dot-name globs and a literal protected file are still refused.

## core 1.68.2 and interjector 1.68.1

- **A memory hold names whom to message.** When the heavy-job queue holds or refuses a job for low memory (the floor or the memory watch), its reason now ends with the orchestrator the session reports to, taken from its dispatch record or else the pinned orchestrator, with the `say` and SendMessage commands, so the session reports there and carries on instead of waiting on the owner. A project with no orchestrator recorded says so. The brief's heavy-jobs note tells sessions to do the same when a job is stopped for low memory.

## core 1.68.1 and interjector 1.68.0

- New start pass: every "should a session start now?" event goes through one set of rules with no model call. `revive` (a restart), `limit-resume` (a usage-limit reset) and a lifted usage stop keep their names and switches, but each now hands the sessions it chose to the pass, which reads the facts (usage stop, plan meter, ceilings, paused projects, roles, waiting answers, the job queue), lets the rules decide each one, and records every decision with the rule that made it (`dispatch/start-pass.json`, the audit log, `list`, and the board's new Start rules section). Dry runs print each session's decision and rule.
- The shipped rules keep the old behaviour behind three locked guards that also hold when a fact cannot be read: during a usage stop, in a paused project and at a project's ceiling nothing resumes, except the orchestrator when an answer or order waits for it and the window is not spent. A restart during a usage stop now resumes nothing.
- New settings `dispatch.start_rules` (a rule file of your own, checked on load: it must keep the guards, and nothing may start before them), `dispatch.judge` (`off`, `local` or `api`: who answers for a session a rule hands to the judge, never on the plan) and `dispatch.judge_model`.
- New `dispatch.py rules show|check|set|disable|enable|undo|seen` and `start-pass --event`. The owner or the orchestrator may change an unlocked rule; each change is logged, layered over the rule file, shown on the board with Undo and flagged until seen.
- A session a restart left during a stop is resumed when the stop lifts; one still running is told the stop is over.
- When the orchestrator cannot be reached (no process, or Remote Control off), the pass files one owner step with the action that restores it, once per drop.

## interjector 1.67.2

A handoff that retires a session is no longer refused because the session cap is full.

- **Net zero against the cap.** A handoff with `--retire` replaces one session with another and adds none: the successor starts, then the retired session stops. The session asking is never counted against the cap, so a primary or sub handing off from itself looked like one extra session and was refused at a full cap. The handoff now counts as net zero, and its plan output says so. A spawn at a full cap, and a handoff that retires a tab (nothing is stopped), are still refused.
- **The health check.** A session that is over its budget and hands off is now retired, so the over-budget finding no longer lingers for sessions whose handoff was only blocked by the cap.

## core 1.68.0 and interjector 1.67.0

The activity journal (docs/JOURNAL.md): every session keeps notes on its work, so the owner can read each project's day, compare days and redirect a project.

- **`gnomonkit journal`** (core). A session records a task with `journal start "<task>" --estimate 45m --usage medium`, made before the work begins, and closes it with `journal done --text "..."`. The script then measures the actual: wall and active minutes, API-equivalent dollars, the plan percent of the 7-day window, and a verdict against the estimate. It also links the commits made since the start and the pull requests recorded for the session. Notes, goals (`goal open|met`; closing a work item meets the goals that name it), planning lists and a day summary go through the same command. When no summary is written, the script builds one from the day. `journal day`, `goals` and `feed --json` read it back.
- **Allocation view.** `usage show` adds, per project with a share, this week's estimated time and plan percent against the actuals, and the estimates of the tasks still running.
- **Planning on a schedule.** A project with a usage share, or with recent journal entries, is due a planning pass every `journal.planning_every_hours` (default 24). The poll tells its running primary once that day. The planning-sessions skill describes the daily pass (`journal plan`, then `journal plan --item ...`).
- **Feed and replies** (interjector). The board server serves `GET /journal.json?days=N`, the feed in the shape an app reads (docs/WHAT-NEEDS-YOU.md, "Journal JSON"). `POST /api/journal-reply` sends the owner's reply on an entry or a day to the project's primary through the answer queue, with the board's proof, and records it in the journal.
- **Recorded without the model** (interjector). Session-dispatch writes records when it starts a session, records a pull request, merges one, when a sub reports done (its running tasks are closed with measured actuals), and at a handoff.
- **Reminders** (both plugins). Every dispatch brief, the session-start context (`journal_note`, off with `GNOMONKIT_JOURNAL_NOTE=off`) and the session-close skill tell sessions to keep the journal. The poll reports, once a day, a session that has worked `journal.silent_hours` (default 3) today with nothing written.
- **Interim day files.** Markdown day notes kept under the dispatch folder's `journal/` are imported on every poll. Importing again adds only what changed since the last import.

## core 1.67.0 and interjector 1.66.0

- `dispatch.py poll` wakes only on what is new. What it reported stays reported across restarts until it has been gone for six hours (an owner ask: fourteen days), so a read that failed part way, a restart or a flap is never reported twice. The standing owner queue is never a wake by itself: an ask is keyed by its step, a read that was not whole is retried on the next poll, and a step first read after a failed read but asked before the last whole read is standing. Close-out findings are keyed by what is wrong, not by counts, and Claude app entries wake only past ten (once per ten). Each wake, `--once` and the heartbeat say how many known findings are held back.
- GitHub calls from Gnomonkit's own commands are paced across every session on the machine (new `gk_ghpace`): a shared token bucket, a shared cool-down with backoff and jitter after a rate-limited answer and a retry, one line when a call waits, and a refusal that says not to loop when the wait would be too long. Issue comments, closes and creates and label lists and creates go through REST. `owner list --json` names the repositories it could not read. Every brief dispatch writes says to back off on a rate limit.
- `work owner list` (and `needs-owner list`) never shows an empty queue for a read GitHub refused: it says which repository it could not read and shows that repository's last good read, kept on this machine; with no earlier copy it says so and exits 3. The board and the poll read such a list as not whole.
- New `dispatch.py keep-working`, run by every poll: an idle background primary with startable work (the items it holds, its subs' items handed back for review, its plan-ready items) gets one "carry on" brief naming the next item, once per item and at most once an hour; an idle sub gets one nudge, then its parent is told. Never a session at a permission prompt, asking the owner something, a tab, paused, or under a usage stop. Settings `dispatch.keep_working`, `keep_working_idle_minutes`, `keep_working_sub_idle_minutes`.
- Owner asks whose work item closed, or whose asking sessions are all gone, are marked stale by the tick and folded out of "Needs you" on the board and in `list`; the poll reports the count.

## interjector 1.67.1

Stop enforcement: the last items from the review of the first fix round.

- **A new usage window is a new stop.** Told and approved state carries across an ordered stop that overlaps a ceiling, a reset hour that drifts by an hour, or a changed ceiling in the same window. When the usage window itself is new, sessions are told again and an earlier approval does not hold.
- **No false "kept working" notice after an upgrade.** A complied row saved by an older version has no compliance time; it is stamped on the next pass instead of counting tool calls made before it complied.
- **A failed usage-watch timer install is logged once** in the stop-enforce log, instead of being retried silently every tick.
- **`stop-enforce --exempt` refuses a name that matches no session** (and an ambiguous prefix) instead of reporting it exempted.
- **The transcript back-search stops at its cap** instead of overshooting it fourfold.

## interjector 1.65.2

A refused start now says what to try next, so a session diagnoses and starts in the same turn instead of asking the user.

- **The next command is in the refusal.** When a start is refused because the project already has a primary, or a session holds the name, the refusal ends with the order to follow: `dispatch.py list --all` filtered to the project to find its newest primary, then `spawn <project> --role primary --task <task> --replace` with a brief naming the ended transcript, then read the exact refusal text that prints. A running holder is sent the work with SendMessage instead.
- **A failed `claude --bg` start.** When the CLI exits non-zero, the error now carries the same next step; text that reads as a permission deny rule is called out as deliberate.
- **Never the user's terminal or settings.json.** The refusals and the session-dispatch skill's new "A start that is refused" section say that a deny rule on `claude --bg` is on purpose, and that only a refusal surviving the diagnosis goes to the user, with its exact text and what was tried.

## core 1.66.3

- **Listing and restoring cleaned-up folders gives the same answer every time.** `local_cleanup.py list` and `restore` scan the holding folder of every drive on Windows; the drives were visited in an unpredictable order, so a restore could pick the wrong batch when more than one drive held one. They are now visited in a fixed order, and `GNOMONKIT_HOLDING_DRIVES=off` limits the scan to the home folder's holding area (the tests set it, so they never read a machine's real holding folders).

## interjector 1.65.1

- The session health check no longer reports the limit-resume timer as never having run on a machine where it runs every few minutes and finds nothing to resume. The timer's pass now records when it ran, and the check reads that (and still understands the older record of the last resume). A guard that only enforces how a command is written, the here-document rule, is now reported as a rule to tell sessions about instead of a probable bug that needs a builder.

## core 1.66.2

- **A rate-limited repository lookup is no longer reported as "no repository".** `gnomonkit work` (and so `spawn --work`) tells a lookup GitHub refused for its rate limit from a folder with no repository: it says the rate limit refused the request and when it resets, retries after short pauses when the reset is close, and never suggests changing a profile setting. When GitHub can't be asked (rate limit or offline), the repository's name is read from the folder's git remote with no network call and shown in the message; work items are still not written there until GitHub confirms the repository is private, or `--repo` / `work.repo` names one.

## core 1.66.1 and interjector 1.65.0

Stop enforcement: the should-fix gaps from an independent review of the merged feature.

- **Only known harness origins are dropped.** Of a prompt's origin kinds only the one verified as harness-written (task notifications) is ignored as approval; a channel, app, peer or unknown kind counts as the owner, since a late stop costs less than a wrongful one. The orchestrator is never flagged for complying and then working.
- **Approval after a hard stop.** A hard-stopped session the owner later prompts is re-checked, becomes approved and is no longer refused by the heavy-job queue.
- **Harness rows are not approval.** The summary a context compaction writes, rows shown only in the transcript and prompts a session scheduled for itself no longer count as the owner's words, so a busy session that compacts is still checked.
- **Overlapping stops.** An ordered stop that starts or is lifted while another is in force keeps each session's state: one already told is not told again, and an approved or complied one stays so.
- **A pass that only looked.** A pass forced to a dry run because another session holds the orchestrator role is logged once per stop and surfaced by the poll, as the no-orchestrator case already was.
- **Complied, then working again.** A session that ended its turn and is later busy with new tool calls or queued jobs is surfaced once (`complied, then kept working`); it is never hard-stopped for it.
- **Usage watch timer** (also core 1.66.1, which ships the setting's catalogue entry). The poll registers the usage watch's timer once an owner ceiling is set (`dispatch.usage_watch_timer`, default true), so stop enforcement's re-checks run while no poll does.

## core 1.66.0

- Two learned triggers, in a new prompt hook (`learned_nudge.py`, switch `GNOMONKIT_LEARNED_NUDGE=off`) and two new `verify-before-asserting` sections. When a prompt reports that a run failed the same way again ("failed again", "same error", "still failing", "second time"), the reply is reminded to read the run's recorded decision trace (reasoning, order of plans, what was dropped and what ran) and state the cause with evidence before proposing a fix, because a tally of failures is a symptom, not a diagnosis. When a prompt asks how a Claude product authenticates or bills (Agent SDK or CLI, subscription or API key, rate limits), the reply is reminded to fetch the current docs first and to state the technical behaviour and the policy separately. Both stay quiet for requests to prevent a repeat, how-tos, code tasks and unrelated chat; each has fire and quiet fixtures.

## interjector 1.64.0

- A primary handoff without `--name` is always numbered. `next_primary_name` returns `<repo>:main-v<N+1>` from a numbered retiring title and `<repo>:main-v2` when the retiring title is not numbered (a task-named primary; `main-v1` when nothing is retired), so the phone never lists the successor under the same name as the primary it replaced.
- A retired primary is renamed `<project> v<N> (retired)`, with no `★`, in its session record, and the handoff's output and the successor's brief give that name for the user's `/rename` (it was `(old)`). Primaries lead with `★`, subs read `<project> › <task>`, and `list` and `board` keep warning about a running primary whose title lacks the `★`.

## core 1.65.5 and interjector 1.63.1

Three guards refused what the instructions sessions get tell them to do. Each now agrees with its instruction:

- **Checker findings file.** The checker may write only under `~/.gnomonkit/reviews/`, but a primary's brief and the session-dispatch skill only said "name the file", so callers named one in the dispatch folder or a job's tmp folder. Both now name the reviews folder, and a refused checker is told the same file name there, so it retries once.
- **Deleting a merged branch.** The destructive-command interlock matched `git branch -D` without regard to case, so git's own safe `git branch -d` was refused too; it no longer is. A forced delete (`git branch -D`, or `git push <remote> --delete`) now goes through when git shows it loses no commit: every commit is on a remote-tracking branch, or has an equivalent patch on the remote's default branch (a rebase merge), the same test session-dispatch's cleanup uses. A branch with work found nowhere else, or a line the guard cannot read (a variable, a glob, an unknown folder, a quoted command), is still refused, and the refusal says so.
- **A checker that cannot write says so.** The checker's instructions and the guard's refusal now tell it to keep the brief's file name under the reviews folder, and, if no findings file can be written, to reply `VERDICT: NOT WRITTEN - <path and why>` with the findings instead of ending quietly.
- **A refused merge.** Claude Code's permission check can refuse a merge in a session nobody is watching. The merge section of every brief now says what happens then: no other route, no permission change; the session tells its parent (or the user) the pull request is green and unmerged, and runs `done --leaving`, and that session merges it.
- **Variables in the dispatch folder.** The protected-file guard read every shell variable as `*`, so `f=notes.md; sed -i ... $f` or `for f in a.md b.md; do ...; done` in the dispatch folder matched the session records. A variable the same bash line sets only to literal words, before any use, is now read as those words. Any other way it could be set (a non-literal value, `read`, `export`, `printf -v`, `+=`, a pipeline or subshell, a use before the assignment) keeps it a wildcard, and a literal value that names a protected file is refused as before.
## core 1.65.4 and interjector 1.63.0

- Local agents: [docs/LOCAL-AGENTS.md](docs/LOCAL-AGENTS.md) defines the command contract Gnomonkit uses to hand a mechanical chore to a model on your own machines (fixed arguments, the data on standard input, one JSON object back naming the model and the machine), what a good local-agent program does (agents and machines as settings, ssh to another machine's loopback, fallback, scrubbing, an unverified label), and what a local agent is and is not trusted with.
- The orchestrator's `poll` can hand a wake of several findings to a local agent before it is printed (`dispatch.wake_digest_command`, empty by default; `dispatch.wake_digest_min`, default 3). The findings come in the agent's order only when that order lists every one exactly once, one `local digest (UNVERIFIED, <model> on <machine>)` headline follows the WAKE line, and a missing, slow or failing agent costs one note line. No Claude model is called.
- `plugins/interjector/wake_digest_eval.py` measures an agent on invented wakes of known urgency against the poll's own order, with a stated bar for turning the digest on.

## interjector 1.62.1

- A successor primary's first turn no longer stops at the pages and sessions its handoff names. The handoff brief now tells it to list recently updated artifacts and read the answers on all of them, run the board, message any idle or waiting session the owner wants running to carry on at once, and never report "nothing to route" while such a session is idle. The same checklist is in the session-dispatch skill.

## core 1.65.3

- The protected-file guard no longer refuses a shell line that only reads or lists. A line made only of listers (`ls`, `dir`, `du`, `stat`, `find` without `-exec`, `-ok`, `-delete`, `-fprint` or `-fls`, `Get-ChildItem`), readers (`cat`, `head`, `tail`, `wc`, `grep`, `rg` without `--pre`, `diff`, `Get-Content`, `Select-String`), filters after a pipe (`sort` without `-o`, `uniq` with no output file, `cut`, `tr`), `for ... do ... done`, a plain `cd` and `echo`, with no redirection to a file, no here-document or here-string, no `$(...)`, no group and no assignment, may name the protected files: listing any of them, reading Claude Code's trust record, the session records or the folder-trust records, and the same line as `ssh`'s remote command or a `bash -c` line whose output reaches only the screen. Reading the grants file's contents still goes through `gnomonkit grants list` and the switch log through `gnomonkit switches list`, and the board token is never read. For find, sort, uniq, rg and du only literal words count (a variable or glob could become an option once the shell expands it), du and find may not read a file list, and a PowerShell listing piped on counts as a read. Every write, move, copy, delete, link and in-place edit is refused as before, and so is anything the guard cannot prove read-only.
- `-h` or `--help` on any `gnomonkit` subcommand is never refused (before a `--`, with `gnomonkit` the program run).
- A refusal now names the command, what it does (reads, writes to, deletes, moves or copies into, names) and the word it refused, and says which reads go through.

## interjector 1.62.0

- Replacing a session no longer leaves the old one behind. `handoff --retire` and `spawn --replace` take the session they stopped (or found ended) out of the session list in the same step, after copying its transcript; a primary they stop is now recorded as retired, so it can no longer linger as "a primary that was not retired". The stop pass does the same for each session it stops.
- More ended sessions qualify for the archive: a sub that ended without `done` (exit, crash, `claude stop`, a usage limit) once the sweep has handed its work to the primary or it left none; a sub or primary `--replace` replaced; and a primary nothing marked retired whose project has a newer primary (superseded). A project's newest primary, a session with a process, a tab, and the ended-session rules in a paused project are never touched.
- New close-out pass with no model call, `dispatch.py tick-closeout`: the sweep, the archive with no age, the old rows resumes leave, and the settling of what `reconcile` finds safe (a clean, merged, quiet worktree and its branch; a merged local branch; a remote branch whose own pull request merged at its head, deleted with a lease). The rules that judge a session ended wait `orphan_grace_minutes` after its last activity, and for revive's turn after the machine starts. It runs on every `poll` and, when no poll has run it for most of an hour, from the health check's timer, a usage stop included. It reports removed, handed off, settled, kept and why (`dispatch/closeout.json`, the board, the audit log); the poll wakes on a failed step and when ended sessions remain but none were removed. `dispatch.cleanup = off` or `ask` makes it report only.
- Resumes: every id a session was resumed from is kept, so a session revived or resumed more than once leaves no old row behind.
- The Claude app keeps an offline entry for every Remote Control session `claude rm` removes, and Claude Code offers no command or API to archive it. Dispatch now records each one (`dispatch.py app-entries`), and `list` and the board name them so they can be archived in the app; `app-entries --cleared` marks them done.

## core 1.65.2 and interjector 1.61.2

- A usage stop is now enforced on every running session in every project, with no model turn: each gets one finish-up message, and the orchestrator's poll and the usage watch's timer check them again (`dispatch.py stop-enforce`, `dispatch.stop_enforce`, `dispatch.stop_enforce_recheck_minutes`). A wrongful stop is worse than a late one: a session that ends its turn after the message has complied, one the owner prompted or sent an interjector note after the stop is approved (nothing dispatch, a timer or another session sends approves), and only a session still busy with new tool calls or queued jobs at two checks in a row is stopped (`claude stop`, nothing deleted). An orchestrator is never stopped, and with no orchestrator identified nobody is.
- The heavy-job queue refuses new jobs from a stopped session and cancels its waiting ones (a running one finishes, or is ended with `queue.stopped_running = cancel`). Each cancelled job is logged with `stop_reason: "usage"`, so it is not offered for rerun while the stop holds. Turning enforcement off empties the stopped list, and the queue ignores a list no pass has rewritten for six hours.
- The orchestrator can exempt one session for work the owner approved (`stop-enforce --exempt SESSION --why TEXT`, logged, expiring). Every message, check, stop, exemption and failed pass is logged and shown on the board's `stop_enforcement` block.

## core 1.65.1 and interjector 1.61.0

- The board can put a failed or stopped heavy-queue job back in line: `POST /api/rerun {"id": N}` (the page's **Run again** under Stopped jobs) runs core's new `queue rerun N --detach`, which checks the job and puts the rerun in line under one lock (a double tap queues it once), then hands it to a background child with no window whose output goes to a log file named in the answer. `/board.json` gains `queue_reruns[]`, the jobs an app may offer it for.
- `queue rerun` now refuses a job that finished ok, has been run again since or is in line again, and one stopped with its session for plan usage while that stop still holds. A rerun keeps the job's kind, size and usage flag and still waits for the memory floor, a slot and game mode.

## core 1.64.1 and interjector 1.60.1

- For a project's primary the context budget is now a warn line: it is told to finish the task in hand and hand off at the next task boundary, so its successor does not relearn half-done work. A higher hard line (`context.hard_line`, automatic by default: 30% over the budget and under the compaction window when that is known) forces the hand-off, and dispatch's automatic hand-off follows at the next prompt. An orchestrating primary reads `GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET` first. The budget and compaction window are never changed.
- The checker agent writes its findings to a file and replies with one verdict line. Every primary's brief (spawn or handoff) and the session-dispatch skill say: no source reading or fixes in the primary's own context, also near the usage warn line.
- New `gnomonkit start-load`: what a session's start context is made of, from its own transcript. The orchestrating primary starts lean by default (`context.orchestrator_start`): no skill routing map, pinned lessons only.
- What the owner types into a retired primary is forwarded verbatim to the project's current primary, and the owner is told where it went. A session list that cannot be read, or any error, is reported as "not forwarded" (never as "no successor"), and text the owner did not type (another session's message, a task notice, a slash command) is never forwarded as theirs.
- New checker write guard: the checker subagent may write only its findings file under `~/.gnomonkit/reviews`; any other file edit it makes is refused.
- Which primaries orchestrate now comes from the health check's shared rule (`gk_orchestrator`), so the health check sees the orchestrator budget as in force. Token counts in the context settings may carry a k or M suffix.

## core 1.63.1 and interjector 1.59.1

- New session health check, `dispatch.py health-check`: a script with no model turn that looks at every session dispatch recorded, in every project and in every kind (orchestrating primary, ordinary primary, sub). From the transcripts it measures the context at start, the growth per prompt, the prompts and hours to the handoff budget, the compactions and the replacements per day, and compares them with the limits in force: the project's budget, the orchestrator's own budget, the compaction point and the model's window.
- It writes one finding per problem, with the recommended value where there is one: a budget reached too soon, a heavy start load, a compaction point too close to the budget, a session compacted before it handed off, a primary replaced too often, a session past its budget that did not hand off, a retired session still receiving input, a sub with no parent, a guard that keeps refusing, and a poller or watch timer that stopped.
- The orchestrator's `poll` runs the check when it is due (`dispatch.health_every_hours`, default 4) and wakes only on a new finding; a clean run wakes nobody. On its first run the poll also registers the check's own timer (`dispatch.health_timer`, default on), so the check also runs while no poll does.
- Limits stay the owner's setting. The check only recommends. `health-check --apply <id>` writes one recommendation into the project's `.claude/settings.local.json` (backed up first; refused when git tracks that file) and logs the change. The board's Health check section and `health-check --status` show the last run, the findings, the limits in force per project and the recent changes.
- The effectiveness collector's budget recommendations now size an orchestrating primary separately from the project's ordinary sessions (a new `orchestrators` list, read from `GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET`). Every row now carries the compaction point, with a warning when it sits less than 50k above the recommended budget.
- An app can read the health check as JSON (`GET /health.json` on the board server, behind the board token): findings with a severity, the limits in force per project, each recommendation with its current and recommended value, and the applied changes, all documented in `docs/WHAT-NEEDS-YOU.md`. Each recommendation can be approved or declined on its own as an ordinary answer to the orchestrator. `health-check --decline` records a decline, so that value wakes nobody again.

## core 1.62.3 and interjector 1.58.2

- The owner's answers to a session's questions now go through an answer queue with the board's proof. An answer typed in the board's Answer form (confirmed with the Confirm action) is stored with the board's proof that the owner gave it. The session it belongs to reads it with `dispatch.py answers next` and acknowledges it with `answers ack`.
- Answers carry the session's link, show on the board page in an Answers section and in the board JSON, and a hook delivers them to a session at its next prompt. The grants guard resolves a command's paths before it matches them (`.`/`..`, `~`/`$HOME`, braces, globs, a `cd` first, folder-level moves and deletes) and refuses a session's direct write to the answers folder, the board token or the session records, but a path an interpreter builds at run time gets past it, so the design rests on the signature: a record is valid only in the queue it was routed to, an acted state carries a mark only the commands can make, an acted answer cannot be replayed, a duplicate id is refused, and a note without the board's proof can only go to the sender's own queue, is printed framed line by line, and is counted apart from the owner's answers. `answers route` checks the target session asked the item.
- How answers are ingested (count, sessions, unclear, dependent, start, model) is read from the owner's settings and listed in the preference catalogue. `docs/WHAT-NEEDS-YOU.md` and the new answer-queue skill describe the flow.

## core 1.62.2 and interjector 1.58.1

- While you play a game, nothing that opens a window or takes focus starts, unless it runs hidden. Game mode now turns on by itself when the foreground app fills its screen (exclusive or borderless) or a launcher reports a running game, as well as by hand and from your games list. It stays on for `game.linger_minutes` after play was last seen. `ramwatch status`, `queue list`, `dispatch.py list` and the board show it, its source and the jobs it holds. A maximized window with a title bar does not count as full screen, and the guard's refusal says to start the queued command in the background.
- The heavy-job queue classes each job as showing a window or not (`--window`, the `game.window_kinds`, the words in `game.window_commands`, or the project's recipes). During play a window job waits until play ends, or runs hidden by the project's `.claude/gnomonkit-hidden-runs.json` recipe when `game.window_jobs` is `hidden`. It steps aside meanwhile, so the jobs behind it still start. When play ends the held jobs start in their turn order, and the board and `list` say how long each waited.
- Game mode no longer holds every heavy job. Work with no window keeps running during play, at below-normal priority, and the queue's jobs together stay within `game.memory_share_pct` of physical memory.
- Game mode now sees play with nothing configured: a running program installed in a launcher's game library (Steam's library folders, Epic's install locations, the Xbox app's folders, plus `game.library_roots`) turns it on. On entering game mode the memory watch unloads the models a local Ollama-style server holds on the GPU (`game.unload_models`, `game.model_server`), once per spell and quietly when no server runs.
- A new guard, the game-mode window guard (block `game_mode`: keep, warn or off on the board's guard switches), refuses a window-showing shell command started outside the queue while game mode is on, and names the queue route. It fails open: when detection cannot tell, nothing is refused.

## core 1.60.14 and interjector 1.56.14

- The memory watch now says why commit is high, not only that it is. On every pass near the commit hold line (`ram.explain_margin_points`), and when `ramwatch diagnose` asks, the elevated task records a read-only breakdown: process private memory grouped by program and kind with count and oldest age, kernel paged and non-paged pool, virtual machines, the share no process holds, helper processes whose parent session has ended (listed for the existing cleanup, never ended by the watch) and, when the remainder or the pool is large, the pool's top tags. `ramwatch status` shows it in two lines, `dispatch.py list` and `gnomonkit ram` carry a cause line, `ramwatch diagnose` asks the task for a fresh breakdown and prints it with no paste (the elevated command stays as the fallback), and the orchestrator tick text requires the cause and lists what an agent may and may not do about it. Off Windows the pool part says it is not available.
- A trim that did not run is recorded with the reason (only commit over its line, game mode, not elevated, cooldown), `status` shows the last trim's age, and a day over a line with no trim is reported by the watch itself (`ram.trim_overdue_hours`).
- The watch is now an active monitor of what grows. Every `ram.history_minutes` it samples commit, per-program private memory, kernel pool, the remainder no process holds and, when elevated, the pool's top tags into a rolling history (`ram.history_keep_hours`). `ramwatch history` prints growth over the last hour, the last day and since start-up as a rate; the steady climber is named with when its climb began and its owner (the program, or the driver files that hold a pool tag, found by a read-only scan kept per tag), as `growing fastest: <what>, <rate>, since <when>` in `ramwatch status` and on the dispatch board line. An alert goes out before the commit line when the climber passes `ram.growth_alert_gb_per_hour` or `ram.growth_alert_share_pct` of the commit limit in an hour. After a restart the first samples are the baseline, so a leak's start shows and the climb before the restart is not blamed.

## core 1.60.12 and interjector 1.56.12
## core 1.61.2 and interjector 1.57.2

- New read-only preference catalogue (`gk_prefs_catalogue.py`): every changeable behaviour as one entry with its key, kind, default, group, scope, tier, question, enforcing components and, for a key only the user may loosen, which direction is stricter, plus the structured stores that keep their own file. A test refuses an entry that names no enforcing component and no later build part.
- New `gk_prefs` reader (`get`, `explain`, `check`) that reports, for every key, the value the component that uses it reads today (each component's own sources and order, checked against the component's own function in tests), and says whether a value was decided or is only the default. The plan name and price follow the effectiveness skill's loader (the subscription-file option and name, bad rows dropped, the row in effect this month), each feature switch is read with the words its own hook uses, the projects root is the folder the grants guard uses (`pref check` and `explain` name it when cleanup, reconcile or dispatch would use another), a source holding only spaces and a profile that starts with a byte-order mark read as the real components read them, and a parity test whose function is missing now fails instead of skipping. A looser user-tier override is reported beside the value, never in place of it. Values that can carry a credential are masked. A missing, broken or unreadable file gives defaults and a reported problem, never an error.
- New `gnomonkit pref show`, `pref check`, `pref migrate` (a dry run that writes nothing and lists what a first import would take, what folds, what it leaves out and the keys it does not know) and `pref coverage`. Nothing is written or moved yet: `profile set` and the existing files remain the way to change settings. The interjector carries byte-identical copies of the two modules. See docs/PREFERENCES.md.

## core 1.60.11 and interjector 1.56.11

- The owner step for accepting Claude Code's trust prompt no longer joins a folder change and `claude` with `&&` or quotes: the command is `claude` alone and the folder is named in the step's text, so it works in PowerShell 5.1, cmd and for a folder whose name holds a quote.
- The refusal a session meets when no grant covers its call (what the dispatcher prints to the agent) now names the board form and the owner step the agent files, instead of a command left for the user. The CI-runner refusal says the agent runs the request command itself, and the folder-trust owner step names the folder in its command.
- The test that sweeps the plugins for terminal-only refusals now reads word forms such as "refuses", joins text split across several constants, and matches the board only as a whole word.

## core 1.60.10 and interjector 1.56.9

- Refusal and block texts name a route that exists. The grants guard, the `op` token guard, the CI-runner guard, the usage-allocation notices, the token refusal, the questions that only a person answers (`grants`, `trust`, `blocks`, `setup security`, the week's picks) and the block footers send the owner to the board form (Switches: grants, token access, CI runners, guard switches, the Usage limits form, the Week picks) and tell the agent to file the step with `dispatch.py needs-owner` instead of pasting a command at the user. A usage limit is also carried out by the orchestrator session on the owner's quoted order. No refusal sends the reader only to a terminal.
- Where no board form exists yet (folder-trust levels, the dispatch session cap, the CI-runner project list, Claude Code's own trust prompt and sign-in, the board token), the text says the agent files the step.
- Which calls are refused, and who may make them, are unchanged. A new test fails if any refusal text holds a terminal-only route with no other route, and checks that every board form a text names exists.

## core 1.60.9 and interjector 1.56.8

- Every role-based command now asks who is running it from process ancestry (the nearest parent the runtime's session list names, checked by start time), never from an environment variable or a flag. A caller that clears or forges its session id is still the session it really is. A detached process (a scheduler, a child that outlived its session) counts as a sub.
- `stop` and `close` act on the caller itself, a session it started, any session for the orchestrator, and, for a project's own primary, any session in that project. `sweep --apply` is for the orchestrator and the owner. A sub may not start a primary, and `--replace` only replaces sessions the caller may act on. `lessons pin`, `retire` and `reword` are for the owner and the orchestrator.
- The board token is read from its file only. With no file, only the owner's own start of the board creates one. An install that set the token only in the `dispatch.board_token` setting is moved once when the owner starts the board (the phone's link keeps working; the value is logged nowhere and the page asks for one rotation); a session that planted that setting is refused, nothing is written, and the owner's step is filed once with the command for this install (steps in OWNER-SWITCHES.md). The link with the token is shown to the owner only.
- Every entry point (dispatch, core, the board's command line) decides the caller once at start, keeps the answer and removes the board's proof from the environment, so an editor launch, `git` in archive and the watcher never inherit it; only the board runner gives a child the proof. A server built without its own token never falls back to a token it held in memory. The profile is matched by `samefile` too, and an edit the tool might match loosely is judged, not waved through. A profile not yet written is matched through an extended-length path prefix too, and the profile guard reads with the shared TOML reader on Pythons below 3.11. The terminal-root rule reads the system's folders from the registry, not from the caller's environment (a per-user install under the local app data folder is not a root). `lessons` refusals name `say`, not the board.
- The owner's step for a missing board token is filed again after the documented undo (a token file written clears the filed-once marker), and its command starts with plain `python`, never the interpreter of the caller that was refused. OWNER-SWITCHES.md now lists the same-user residuals the guard cannot close: a script can write the token file without naming it, and a command can be started under an accepted terminal host, so the owner check can be forged; the board's log shows every token change. The profile-path comparison also strips the forward-slash spelling of the extended-length prefix.
- Every board server checks each request against the token file, and the file is replaced whole, so a rotation reaches all of them at once. The board has a Rotate token control in Switches (two presses) that moves the page to the new link. A session the board starts no longer inherits the board's proof.
- The personal profile's `blocks.*` and `projects.root` are guarded for the file tools only (real path, byte-order mark read, a repair of an already-broken profile allowed when the guarded values it can read stay the same); a shell command that writes the profile is not matched, as documented. `gnomonkit profile set|unset` of those keys is for the owner. Refusals name the board or the orchestrator's `say`, never a terminal. `projects.root` has no board route yet.
- Documented in OWNER-SWITCHES.md: the routes that stay open to the same operating-system user, a session listening on the board's port while the board is down, and why an agent session may still start a second board server (it is shown the address only).

## core 1.60.7

- The grants guard reads a sed script, echo or printf's text as text, not as a command, when nothing in the call can run it: it prints to the screen, or writes only literal document files (`.md`, `.txt`, `.rst`, `.adoc`, `.html`, `.css`, `.csv`, with no part of the full path starting with a dot; a sed in place only with a bare `-i`), and every other command in the call is calm. Calm is a plain `cd`, `cat`, `head`, `tail`, `wc`, `ls`, `grep`, `git add|commit|status|diff|log|push` and `gh pr|issue` with the subcommands and options listed in the core README, by their exact spellings and with no assignment in front. Anything else in the call, including any other option or an abbreviation of one, leaves the text scanned as before, so a sed that edits a doc and is then committed, or an echo that mentions a guarded command, no longer gets refused.
- A file written earlier in the call is also followed into nested shells (`bash -c`), through globs, braces and `NAME=file` assignments, and through a reader that copies it (`cat a.sh > b.sh`). A plain `cat <file>` in a commit message or PR body (`$(cat a.md)`), and a reader piped only into other readers, still read as text.

## core 1.60.6 and interjector 1.56.7

- The board has a Switches section with every protected switch: the orchestration grants (add, remove), folder trust (Trust now), token access (allow, revoke, the session variables, the `op` guard's variable), CI-runner answers, the agent jobs' monthly spend cap and each guard that has levels. Each form runs core's own command with `--from-board`, checked against the board server's token like the usage limits.
- Every change to those switches goes into a new switch log (`~/.gnomonkit/switches/audit.jsonl`) before it is made, with what its Undo puts back. The board lists the latest changes with Undo; an Undo refuses when a later change replaced it, when the logged row does not validate, or when it was already undone.
- The orchestrator session may add a grant on the owner's order (`--order "<the owner's words>"`), decided by role, and only for its own project in one sibling project folder (a folder beside the project the grants file names as the orchestrator; the bound reads nothing but the grants file), for starting, messaging, handing off and stopping sessions there. The grants file must already name that project as the orchestrator (a grant from it that may start and message sessions in another project); the orchestrator pick under Usage limits alone does not, and a project that sits directly in a drive root, a network share's root or the home folder gets no orders; it never removes a grant or changes which project the grants name as the orchestrator. The board flags such a change until the owner presses Seen. Token access, CI answers and the guard switches stay board taps.
- New `blocks set ID keep|warn|off` and `switches list|undo|seen`. `usage orders` gains a terminal route with the confirm word. Removing a grant or revoking a token from the board names what it expects at that number, so a list that changed since the page was drawn changes nothing.
- The grants guard covers the new commands and the switch log. It also reads the protected variable names when they are set inside a function body, braces, a loop or an if branch, or after `time -p`. No refusal for these switches tells anyone to open a terminal: each names its place on the board.

## core 1.60.5 and interjector 1.56.6

- Finished sessions' leftovers are cleaned up by default: `dispatch.cleanup` is now `safe`, which removes only what is merged, clean and labelled (folders go to the holding area and can be restored) and hands unfinished work to the project's primary. This changes on upgrade for anyone who never set it; set it to `off` to only report them. An invalid explicit value now falls back to `safe`, not `off`.
- Setup security asks which project is your orchestrator (proposing the one picked on the board, else the project the terminal is in) and writes its grant as that project to `<projects root>/**`, so the grants name one orchestrator project and projects added later need no grant. An existing grants file is left untouched: this applies only after the security setup is run again.
- The orchestrator's own project is no longer stopped by its weekly usage share, so the owner's order to lift or change a share always reaches it. Other projects are stopped as before, and the plan stop line (the ceilings) still applies to it.

## core 1.60.4 and interjector 1.56.5

- The session list no longer calls the heredoc guard a probable bug when agents trip its format rule. A format rule (one that refuses a way of writing a command, not the work) is counted apart in the block log: a refusal the session recovers from, by its next call going through, raises nothing; a session refused three times in a row gets an `agent stuck on a format rule` line; ten or more recovered retries in an hour get a `wasted retries` line. A protective guard repeating is still flagged as a probable bug. The heredoc guard itself and its override are unchanged, and its refusal now says it is a format rule.
- A subagent or fresh session is told the heredoc rule when it starts (a new `SubagentStart` hook and a line in the session-start context): text with a backslash or triple quotes goes in a file that is passed on, not in a heredoc.
- The turn-end nudge no longer names a sub the session list does not show or shows ended: a record outlives a session that ended without `done`, so the nudge now checks `claude agents --json --all` before naming one (an unreadable list leaves the old behaviour).

## interjector 1.56.4

- A spawn brief or handoff seed written from inside a Claude Code session now opens with a line naming the session that wrote it (its recorded name, else the first eight characters of its id) and saying the text is that session's wording, not the owner's, except passages marked as a quote with a date. The sender comes from the calling session's own environment and roles record, never from the text or a flag. A brief written at a plain terminal gets no such line. A brief written by a script or scheduled task with no console also gets the line, with the sender given as unknown.
- A caller that clears its session id still gets the line, with the sender given as unknown, so the line cannot say which session wrote it. Telling such a caller apart is tracked on item 536, which moves the checks to process ancestry.
- Notes the dispatch tool writes itself now carry their own source label ("from session dispatch", "from dispatch cleanup", "from the dispatch close-out review") instead of falling back to the watcher label. Cleanup and close-out notes are no longer filed under the orchestrator source, so they no longer expire on the next prompt; they stay until delivered. None reads as the user.
- A relayed note's label shows the sending session's name when its roles record has one, not only the first eight characters of the id.

## core 1.60.3 and interjector 1.56.3

- The orchestrator's limit orders need no step from the owner. With no pick on the board, the orchestrator project is the one project the orchestration grants let start and message other projects' sessions. A board pick still wins and the board switch still turns the orders off; the profile, environment variables and session records never name the project.
- When the grants name no such project or more than one, or the file has a problem, `usage show` and the board say why in plain words, and the board's pick names one.
- `usage show` says in one line who may change limits and why. No usage refusal, guard message or board label tells the owner to use a terminal or to switch something on first; each refusal an agent sees says what the agent does instead.
- The orchestrator now changes limits both ways on the owner's order: it may set, lower, raise or remove a stop line, a share or the budget, and grant a lift. Each change is logged with the order and shown on the board with Undo; a loosening is flagged until the owner presses Seen. Every other agent caller is refused.
- The command finds which session runs it from process ancestry (the nearest parent the runtime's session list names, checked by start time), not from environment variables; a variable that disagrees with the ancestry refuses the call, and a process with a Claude ancestor is never the terminal.
- With no project or several in the grants, the board offers each candidate as a one-tap pick, and `usage show` names them. A grant whose `from` is a pattern never counts.
- The grants guard now also refuses an agent setting `GNOMONKIT_BOARD_ACTION`, and adopting a session as a primary of the orchestrator project from any session but the orchestrator.
- A budget, share or stop line that is not a finite number is refused in the write path too, not only on the command line.
- When the grants guard cannot load, the hook runner's fail-closed check now also blocks a call naming the session records, the usage log, the board token, the board-action variable or a `dispatch.py adopt`, so a broken guard does not open the limit route.
- A process with no Claude ancestor counts as the owner at a terminal only when its parents form an unbroken chain, every start time known and in order, up to a known interactive root (the desktop shell, Windows Terminal, an ssh or console login, a terminal emulator). An orphaned process, a scheduled task, a service, a detached tmux server or a chain whose start times can't be read is an agent and refused.
- The process table on macOS and Linux reads `ps`'s `etime`, which both have, so a terminal on either is recognised.
- Every terminal-route change is on the board with Undo, and a terminal-route loosening is flagged as "loosened at a terminal" until the owner presses Seen. A flagged change stays listed until it is seen or undone, however many changes follow.
- A subagent inside the orchestrator session is refused: the guard turns away a limit command whose tool call carries a subagent id.
- The orchestrator check reads the runtime's own session list, never the `GNOMONKIT_CLAUDE_CMD` test override, and the grants guard (and its fail-closed fallback) now refuses an agent setting that variable.
- The grants guard now sees a guarded variable assigned a quoted value (`NAME='x' command`); before, the quotes hid both the assignment and the command after it.
- Undo refuses a logged budget that is not finite, or a plan budget above 100.
- The docs state the boundary: recognisable routes are stopped; code running as the same user that gets itself started by the desktop shell or an emulator window, or forges a parent, is caught only by the audit log and the board's flag, Undo and Seen.

## core 1.60.1 and interjector 1.56.1

- The route a limit change took (`board`, `terminal` or `order`) is now proven inside the write path instead of taken from the caller: a direct call labelled `board` or `terminal` without the board token or a real terminal counts as an order and can only tighten. A pseudo-terminal inside an agent session is never the terminal.
- The grants guard now also refuses agent reads and writes of the board's token file.
- `usage budget nan|inf` and a budget row with no amount are refused with a message instead of a traceback.
- The board flags every change the orchestrator made until the owner presses Seen, tightenings included.
- The docs now state the boundary: tighten-only holds for any caller of the command; a script that writes the allocation file directly is stopped only by the guard's text check, as before.

## core 1.60.0 and interjector 1.56.0

- The orchestrator can carry out the owner's limit orders. The role goes to the live primary of the project the owner picks on the board, not to a stored session id, so a replaced primary keeps it. Nothing an agent can write names that project; until the owner picks, the board suggests one and no session holds the role. The switch is on by default; the board turns it off and on, and an older switch file is still read.
- The grants guard now also keeps agents from writing session-dispatch's records (`dispatch/roles.json`) and the usage log (`usage/audit.jsonl`).
- Each limit change is logged before it is made (an order that can't be logged is refused) and made as a compare-and-set under a lock; undo refuses to overwrite a later change or to act on a malformed log row.
- An order needs the owner's words: `usage budget|allow|lift|ceiling ... --order "<words>"`. The audit log records the session, the old and new value and the order; the board lists each change with Undo, and flags a loosening until the owner presses Seen. `usage undo` and `usage seen` take the board token only.
- Subs and other projects' primaries are refused with the orchestrator's name; with the switch off the refusal says so and where the switch is. No usage refusal, from the command or the guard, sends the owner to a terminal.

## interjector 1.55.8

- A session cap saved in the `env` block of the user settings file no longer stops every start from a Claude session. For a session the saved cap is the `max_sessions` option, else `GNOMONKIT_DISPATCH_MAX` in the `env` block of the user-level settings file (read from the file, never from project settings), else the default. An inherited environment value equal to it is the saved cap; one above it (or 0) is ignored with one stderr note naming where the cap is saved, instead of a refusal. `--max` above the saved cap is still refused, and the refusal names where the cap is saved; lowering by flag or environment still works for one call. A missing or malformed settings file falls back to the option or the default. What this is not: the settings file is writable by the same operating-system user, so this keeps a runaway session bounded by default and is not a hard boundary; item 536 moves the checks to process ancestry.

## core 1.59.8 and interjector 1.55.7

- A flag a session passes no longer overrides its own record. In a Claude session, `--max` and the cap's environment override are refused when they would raise the saved session cap or lift it, and still lower it for one call; `--session` on `done`, `pr` and `label` is allowed only for the session itself, a session it started, or a primary; and `ram --apply --yes` and `health --fix --yes` are logged with the caller and refused from a sub. A session with no roles record counts as a sub. What this does not stop: who the caller is, and the saved cap itself, are both read from the session's own environment, so a caller that clears its session id, or sets the saved-cap option variable on its own command line, still gets past these checks. Item 536 moves every check to process ancestry and closes that.

## core 1.59.7

- A guard that cannot load now fails closed. If `grants_guard` or `sync_guard` fails to import (a syntax error after an update) or raises, the hook runner blocks any call whose text names a protected file, setting or the sync folder, and says the guard failed to load and how the session reports it; ordinary calls still run. Before, the failure was treated as allowed and opened every protected file.

## core 1.59.6, portal 1.0.3 and supply-chain 1.0.7

- The usage-share block and its 80% warning now name the phone board's usage form first. The terminal command is given only as the same change at a desk, not as "run this yourself in a terminal".
- patch-review says what its exit codes and HIGH flags really do: the tool exits 1, and nothing else holds the merge. Exit 2 means nothing was flagged but a package could not be reviewed.
- The portal skill says `token init --force` signs everyone out only once the portal restarts.

## interjector 1.55.6

- A note relayed with `python -m interjector say` (or `hold`/`block`) from inside another Claude Code session is now labelled with the sending session ("from another session, <id>, not the user") instead of "from the user", so a peer's request is not read as an owner instruction. Notes typed at a plain terminal stay labelled as the user's.

## interjector 1.55.5

- `spawn --role primary` no longer refuses because of a primary that has already ended: the one-primary check now uses the same liveness test as `list` (a session with a last state but no process is ended). `--replace` now also takes the primary slot from a live primary with a different name, and the refusal names `--replace` as a way forward.

## interjector 1.55.4

- `dispatch.py reconcile` no longer advises deleting the permanent branches of a promotion chain (dev, test, beta and so on). A branch on the new `keep_branches` setting (default: main, master, dev, develop, test, staging, beta, release) or one that is the base of any open or merged pull request is never listed as a leftover; an ordinary merged feature branch still is.

## interjector 1.55.3

- The board data (`/board.json` and the page) now carries `usage_orders`: the owner's orchestrator switch, the named session, the latest limit changes and the limits in force (stop line, per-project lines and shares, budget). Before, the switch always showed off with no changes, and the phone app could not show either. The page also lists the limits in force.

## core 1.59.5 and interjector 1.55.2

- Every usage limit can be set, changed and removed from the phone board, with no terminal: the stop line for every project or one project, a project's share, the weekly budget, and a lift for the week. Same board token, same commands and audit entry as the terminal (`via: board`). The board also lists the latest limit changes: when, what, by whom.
- A new owner switch, off by default: "The orchestrator may change usage limits on my order". It names one primary session; while it is on, only that session may run `usage budget|allow|lift|ceiling` (logged `via: order`). Only the board token can turn it on or off, a session never can, and `usage show` says where it stands. The guard message and the terminal refusal now say where to switch it on.
- `docs/OWNER-SWITCHES.md` states the principle (protected defaults, every protection has an owner-facing switch, nothing hard-wired against the owner) and lists the other guards that are still terminal-only.

## core 1.59.4 and interjector 1.55.1

- The owner's phone can set the plan percent where every project stops: the board page has a "Stop all projects at N% of the weekly plan" box (press Set twice to confirm). It runs `usage ceiling all N --from-board`, which needs the board server's token, so a session cannot use it, and the change is logged with `via: board`. It sets or changes the line only; removing it, a per-project line, and raising any other limit stay terminal-only.
- `usage show` says when no ceiling is set.

## core 1.59.3

- The owner queue no longer cuts asks short or shows stale ones:
  - A queue row carries the newest ask's full detail and command (they were cut at 600 and 500
    characters) and the issue body (`body`, with `body_cut` and the issue `url` when a very long body
    was cut).
  - A row's command and detail come from the newest ask only; an ask without a command shows none, not
    an older ask's.
  - `work owner settle` and `list` judge only the title and the newest ask's links, so an item whose
    old links all merged is no longer hidden while its current step is open. A bare `#N` in a text that
    also names another repository is never matched to the item's own repository, and such an item is
    not settled on a guess.

## interjector 1.55.0

- Starting a project's session no longer bounces on a primary that has ended:
  - `spawn --role primary` treats an ended primary as absent, even when the session list kept a stale
    status for it, and says which ended record the new one took the place of.
  - `revive --only ID` resumes a named ended session, including a stopped one, instead of skipping it as
    already resumed after the restart.
  - When nothing is resumed, the message says why and points at `dispatch.py spawn`; for an old id it
    names the project's newest primary.

## core 1.59.2

- The grants guard no longer refuses honest session-dispatch commands because their free text mentions a
  protected file or the plan meter. More of `dispatch.py`'s text options are read as text (`--leaving`,
  `--prompt`, `--name`, `--as`, `--no-work`, `--ignore-plan`), an abbreviated option such as `--not` is
  read like the full one unless it could also mean a file option, `python -X utf8 dispatch.py` is
  recognised as the script, and a bare `dispatch.py` counts after a `cd` into its folder. Option values that
  name a file or folder (`--body-file`, `--prompt-file`, `--file`, `--project`) are still checked, and so
  are real reads or writes of the protected files and the owner-only subcommands.

## core 1.59.1

- `ramwatch install` registers its task again. Its administrator step handed the task name to Windows
  PowerShell 5.1 as an argument array, which 5.1 joins with bare spaces, so 'Gnomonkit RAM watch' reached
  schtasks as three words and was refused in a hidden window. The arguments now go as one string quoted by
  Windows' own rules, and when schtasks refuses, its own message is printed.
- `mcp login-task` can replace a login task that was first registered from an Administrator terminal. Such
  a task belongs to Administrators, so a normal terminal can't overwrite it, and the command refuses an
  elevated one. It now deletes the old task through one administrator prompt and registers the new one as
  your own account, so it never needs administrator rights again.

## core 1.59.0, interjector 1.54.0

- New `gnomonkit tokens`: one owner-controlled list (`~/.gnomonkit/token-access.toml`, default deny) of which
  projects' sessions may use which stored token variable, set only by you in a terminal (`tokens allow`,
  `revoke`), kept from agents like the grants file. A session uses an allowed token with `gnomonkit tokens
  run --var NAME -- <command>`, which puts the variable (read from the environment or your Windows
  user-level variables) into that command's environment only and masks it in the output; a session that is
  not allowed gets a refusal naming the command you run.
- Session-dispatch copies the variables you list (`tokens session-vars add NAME`) from your user-level
  variables into every session it starts or revives that lacks them.
- New 1Password token guard: once you name the variable that holds your service account token
  (`tokens op-var NAME`), an `op` call in a session without it is refused with the one-line fix instead of
  opening the desktop app's approval prompt, and a session-start note says how to load it inline. Off until
  you set the name.

## interjector 1.53.0

- After a restart, `revive` and the usage-limit resume remove the old row of each resumed session once its
  fork runs, so the session list shows one row per name. The old transcript is copied to dispatch/archive/
  first. `archive --apply` also clears twins an earlier restart left.
- `archive` no longer counts a background row with no process as running because its last state was
  blocked or working, so a retired predecessor left by a handoff can be archived.

## core 1.58.0, interjector 1.52.0

- New `gnomonkit ramwatch`: a memory watch that runs on its own every few minutes as a scheduled task, with no
  model turn. It logs free memory, the commit charge and the biggest processes. When physical memory in use
  crosses `ram.trim_used_pct`, it empties working sets and the standby list, as a RAM tool does by hand. It
  logs left-over helper processes (a test runner or language server whose worktree is gone or whose parent
  died), and stops them only once you set `ram.reap` to `on`. It alerts you only when a trim didn't help.
  Install it once with `gnomonkit ramwatch install` from a normal terminal (one administrator prompt).
- Heavy jobs now hold while the watch reads memory or commit over a threshold, and during game mode. Light
  jobs still run, and the first job in line still starts once nothing else runs.
- Game mode: `gnomonkit ramwatch game on` holds heavy jobs and trims once, and `game off` ends it. List your
  games in `ram.game_processes` and it switches on by itself while one runs.
- `gnomonkit ramwatch diagnose` prints one command that runs a read-only diagnostic with administrator
  rights. It covers VMs, WSL and Docker, every process's private commit, the kernel pools by tag, and the
  page file peak, to find what holds a large commit charge.
- `dispatch.py list` (interjector) prints a `memory:` line while memory is over a threshold, and says so when
  the watch has stopped.
- `gnomonkit ram` reads each process's session id, so the watch never touches another user's processes.

## core 1.57.1

- The heredoc guard's refusal now leads with what to do: write the content to a file with the Write tool and
  run that file. It also says a quoted delimiter (`<<'EOF'`) is blocked the same way, so a session doesn't
  retry with one.
- The irreversible-action interlock's refusal now says the listing alone isn't enough: re-issue the command
  with `# interlock-ok: <what you enumerated>` on it, because the guard keeps no record of the listing.
- `gnomonkit agent-jobs install` refuses up front where there is no systemd (macOS included) and names the
  alternative (run `gnomonkit agent-jobs due` from cron or launchd). A failing `systemctl` call is now
  reported instead of ignored.
- Running a guard's test script on its own no longer writes its refusals into `~/.gnomonkit/guard-blocks.jsonl`,
  where they showed up as real blocks.
- The leak gate (`scripts/leakcheck.py`) now fails on a file it cannot read instead of skipping it unchecked.
  A tracked file deleted from the working tree is still skipped under `--all`.

## core 1.57.0, interjector 1.51.0

- The CI-runner guard's answer is now no, with a request process for a project that truly needs a runner.
  A `ci-justification:` line no longer lets a call through. The refusal says to run the checks locally
  (naming the repository's gate script when there is one) and gives the request command:
  `gnomonkit ci request --project <dir> --reason "<why>"` files one owner-queue item per project, shown
  under Needs you in `dispatch.py list`. Only you answer it, in a terminal: `gnomonkit ci allow <dir>` adds
  the project to `~/.gnomonkit/ci-runners.toml` and closes the request; `gnomonkit ci deny <dir>`, or no
  answer, keeps it blocked. Agents can't run `ci allow` or `ci deny` or edit that file (the grants guard).
  `gnomonkit ci request --from-log` turns justifications logged before this change into requests, and
  `dispatch.py list` says when any are waiting. Reading the CI-runner setting with grep or cat is no longer
  refused.

## core 1.56.0, interjector 1.50.0

- CI runners only where they are needed. A new setting, `delivery.ci_runner_projects` (or the core option
  `ci_runner_projects`), lists the projects that may use CI runners. In any other project the new CI-runner
  guard refuses a CI file edit that leaves a runner job in it, a shell write into a workflow folder,
  registering or starting a runner, `gh workflow run`, `gh run rerun` and setting a runner-selection
  variable, and says how to run the check locally instead. A call that carries
  `ci-justification: <why it can't be verified locally>` goes through; the reason is added to
  `~/.gnomonkit/ci-justifications.jsonl` and `dispatch.py list` shows each new one once. An agent can't
  change the list. Unset, the guard is off.

## core 1.55.0, interjector 1.49.0

- A guard that keeps refusing no longer goes unnoticed. Every refusal by one of Gnomonkit's checks adds a
  line to `~/.gnomonkit/guard-blocks.jsonl` with the time, the check and rule, the session and the kind of
  call, never the call's text. When the same rule refuses in two or more sessions, or three or more times,
  within an hour, `dispatch.py list` (and so the primary's hourly tick) prints a `guard is blocking` line
  naming the rule and the counts.
- Every refusal now ends by asking the blocked session to tell its primary when the block looks wrong, as a
  probable guard bug.

## core 1.54.1

- The grants guard lets a session reply to a cross-session message. The address in a message's `from`
  attribute is a pipe that the session list doesn't show, so the guard refused every reply as an unknown
  session. It now maps the pipe to its session through Claude Code's session records and applies the
  normal message grant to that session. A pipe that no listed session owns is still refused.

## core 1.54.0

- Shared MCP servers stay shared. When no shared copy is up, `gnomonkit mcp relay` starts it itself,
  detached from the session, behind a lock so only one starts. A relay runs a private copy only when that
  start fails or takes longer than 15 seconds, and it logs the reason.
- `mcp serve` restarts its server when it exits, with a growing pause between tries, and gives up after six
  failed starts in a row. Every start and exit, with the exit code and the server's last error lines, goes to
  `~/.gnomonkit/mcp/NAME.log`.
- A relay on a private copy moves its session to the shared copy once one is up, with no restart and no
  reconnect, and stops the private copy after it answers what it was already asked. A relay that loses
  the shared copy starts it again and reopens its session there.
- `mcp status` counts each copy's whole process tree, not just its launcher. It says how many sessions use
  the shared copy, how many run a private copy and what those cost, how many a config starts directly, and
  shows the log's last lines. This holds for every server in `mcp.toml`.
- `mcp login-task` registers the task with no 72-hour run limit, keeps it running on battery, and starts it
  again after a failed start. A second `mcp serve` exits 0 when a shared copy is already running.
- `gnomonkit ram --clean` no longer treats a shared copy started by a relay as an orphan.

## core 1.53.1, interjector 1.48.1

- The grants refusal's off-text names the setup command only, so its footer does not repeat the
  grants command.

## core 1.53.0, interjector 1.48.0

- Setup lists every check Gnomonkit adds on top of Claude Code, in plain words with a one-line reason:
  `gnomonkit blocks` prints them and `gnomonkit blocks setup` (terminal only; `setup security` runs it
  too) lets you keep, loosen (warn instead of block) or turn off each one that has a switch. Choices are
  stored in the profile (`blocks.*`, `work.approval_watch`); `profile set` and `profile unset` refuse
  `blocks.*` outside a terminal.
- Every block message names Gnomonkit (not Claude Code) and says how to switch that check off. The
  checks guarding your permissions (grants, protected files, the grants guard's fail-safe, sync guard)
  have no switch, and setup says why: an agent could switch them off for itself. The protected-file
  entry says that a read-only shell command naming `~/.claude.json` is refused too, and that the Read
  tool stays allowed. The usage share and the dispatch session cap are changed with their own settings.
- The core README's list of checks that can block now includes the approval watch, the grants guard's
  fail-safe, the dispatch turn-end nudge, the worktree guard in dispatched sessions, the dispatch session
  cap and the usage allocation, and a test keeps it, and the list of hooks that can block, in step with
  the code.

## core 1.52.0, interjector 1.47.0

- Orchestration works out of the box: with no grants file and a known projects root (the
  `GNOMONKIT_PROJECTS_ROOT` setting, the plugin option or the profile's `projects.root`), Gnomonkit's
  default grant lets sessions start, hand off to, message and stop sessions anywhere under that root. A
  drive root, the home folder, a relative path or a missing folder is never accepted as the root.
- Every allow that came from the default says so (the audit log, `grants list`, `grants check` and
  dispatch output); `setup security` asks "Approve the default?" and then "Choose something stricter?".
  Answering no to the default records a grants file with no grants, which refuses everything.
- Refusals name Gnomonkit's grants check (not Claude Code), and say what to do. A `/*` grant that missed
  a deeper folder gets one `grants add ... /**` line and a `grants remove` line; a second refusal for
  another project points at the cause and offers the single root-level `/**` line.
- The onboarding and session-dispatch skills and `docs/ONBOARDING.md` describe the default.

## core 1.51.2, interjector 1.46.2

- Fixed: the grants guard read a Git Bash drive path such as `/c/Projects/app` as `C:/c/Projects/app`,
  so `cd /c/Projects/app && claude --bg ...` was refused although a grant covered `C:/Projects/app`.
  On Windows, `/<letter>/...` and `/cygdrive/<letter>/...` are now read as `<LETTER>:/...` (any drive
  letter, either case) wherever the grants compare folders, including a `cd` the guard follows.

## core 1.51.1, interjector 1.46.1

- A handoff now tells every session that reports to the retired one, in the same step, so nobody
  announces a successor by hand and no report goes to a retired session:
  - its running subs, as before (each moves to the successor and gets one note);
  - when it retires a primary, every running primary in another project that it orchestrates. A
    primary's record now names its orchestrator: the session whose `spawn` or `handoff` started it from
    another project. It keeps that orchestrator across its own handoffs, and the orchestrator's handoff
    passes it to the successor. Older records are matched by their parent id.
- Each orchestrated primary gets one note: the old name, the new one, "report to the new one from now on",
  and `say --session <folder>` to reach it. The message grant is checked as for `say`, and a refusal is
  listed, never worked round. Paused projects and primaries with no live session get no note and are
  listed as not told.
- The handoff's output and the successor's brief list who was told and who was not; `--dry-run` shows
  who would be.
- `handoff --auto` still notes every other project's primary, and no session gets two notes.
- Fixed: a sub that handed itself off had its successor recorded as a sub of the retired sub, so the
  handoff carried the successor to itself. The successor now reports to the retired sub's parent.
- The session-dispatch and session-close skills say an orchestrator never announces a successor by hand.

## interjector 1.46.0

- The board shows the roadmap and the week:
  - `board --json` and `/board.json` gain `roadmap` and `week`, core's JSON as documented in
    docs/ROADMAP.md; the server reads them in the background and serves the last copy.
  - The page gains a Week section (picks, a bar of the estimate against what is left, the verdict,
    per-product subtotals) and a Roadmap section per product, milestones as timeline rows with their
    items folded underneath.
  - On the served page, Pick and Unpick run core's `work week pick|unpick` with the board's token, and
    are logged like every board action.
  - The plain text board prints one `Week:` line.
- docs/WHAT-NEEDS-YOU.md lists every key of the board JSON, `usage` and `agent_jobs` included.

## core 1.51.0, interjector 1.45.0

- New `gnomonkit work roadmap` shows each product's milestones as a timeline:
  - Products come from the settings and folders Gnomonkit already knows; no new registry.
  - Each milestone has its due date, open and closed counts, estimate, and a projected week from the
    product's weekly percent (its usage share, else an even split), marked late when past due.
  - Open items show state, holder, blockers, size and estimate; the last four weeks show items closed
    and their real cost. GitHub reads are bounded and cached; an unreadable repository is named.
- New `gnomonkit work week`: the owner's picks for this week against what is left of the plan:
  - `show` gives per-product subtotals, the total against the plan and the overall ceiling, a verdict
    (fits, tight, over) and the real cost so far; `suggest` proposes items, read only.
  - `pick`, `unpick` and `clear` are the owner's only, from a terminal or the board page; agents are
    refused and kept out of the picks file. Every change is logged.
  - A pick is a priority, not an order to start anything; the skills say so.
- See docs/ROADMAP.md, including the JSON contract both commands keep.

## core 1.50.0

- New `gnomonkit work estimate` forecasts what open work will need, learned from the cost ledger:
  - An item's estimate is a median and middle half in USD and in percent of the weekly plan, from
    finished items of the same repository and size, shrunk toward wider classes when few.
  - `--milestone M` sums a milestone's open items by resampling, so the spread stays honest.
  - `--check` measures the error by leave-one-out, and every estimate shows that error.
  - With too few finished items it says so instead of giving a number; with no plan rate, USD only.
- New `gnomonkit work size REF S|M|L` and `work new --size` set an item's rough size.
- The limit meter gains one conversion from weighted USD to plan percent, used by the estimates.

## core 1.49.0, interjector 1.44.0

- New `gnomonkit work cost` measures what a work item cost in weighted work (API-equivalent dollars):
  - It counts the turns of every session that held the item, subagents included, only while that
    session held it.
  - Where a transcript is gone, the limit meter's samples stand in and the figure is marked incomplete.
- The figure is saved to a local cost ledger, `$GNOMONKIT_HOME/work/cost-ledger.jsonl`:
  - `work close` saves it, and so does dispatch when a sub started for the item settles.
  - `work cost --backfill` saves closed items whose transcripts still exist.
  - A saved cost is never lowered. Nothing about cost is written to GitHub.
- A work item may carry a `Size: S|M|L` line, the class its usage estimate will be learned from.
- See docs/WORK-COST.md.

## core 1.48.0, interjector 1.43.0

- New `gnomonkit agent-jobs` runs small recurring jobs as Claude Managed Agents sessions, billed to an API
  key instead of the subscription:
  - A job is a TOML file in the folder named by the new `agent_jobs.folder` setting.
  - A local command with no model gathers each job's input.
  - By default the session has no tools and a network with no allowed hosts.
  - Each session's platform budget is the job's `max_cost_usd`.
- A monthly spend cap applies across all jobs:
  - A run that would pass it is refused and shown on the board.
  - With no cap set, nothing runs.
  - The cap is set only in a terminal with `agent-jobs cap`, and the core guard hook keeps agents off
    the cap file and the command.
- `agent-jobs install` turns the schedule on: a Scheduled Task on Windows, a systemd user timer on Linux.
  It runs the due jobs every 15 minutes.
- The key comes from a Credential Manager entry or an environment variable, and is never printed or stored.
- The board gains an **Agent jobs** section:
  - spend against the cap;
  - refusals and failures;
  - each job's last result.
- See docs/AGENT-JOBS.md.

## core 1.47.0, interjector 1.42.0

- Usage ceilings and the usage watch. Sub-sessions can't read the plan's usage, so a scheduled check now
  reads it for them.
  - Core: `gnomonkit usage ceiling FOLDER|all PERCENT|none` sets the 7-day plan percent where a project's
    work stops, or one for every project. It is terminal only, like `usage allow`, and the grants guard
    refuses it for agents. `usage show` (and `--json`) lists each ceiling's level against the reading.
  - Interjector: `dispatch.py usage-watch` messages each project's running primary:
    - a warning a few points before its ceiling (finish the current step, start no builder);
    - a stop order at the ceiling (stop starting work, write your state, end the turn, no wake-ups).
    - Each goes once per window, uses no model, and never stops a session.
    - `--install` registers a 5-minute task (Windows Scheduled Task, systemd timer or launchd agent) on
      limit-resume's timer code.
    - `--status` and the board show the reading and each ceiling's level.
  - `limit-resume` doesn't resume a project at its ceiling.
  - Sessions that aren't subs, in a project with a ceiling, are told at start to obey the watch's notes.

## core 1.46.0, interjector 1.41.0

- The plan reading is now recorded. Until now nothing wrote `~/.gnomonkit/plan-meter.json`, so
  `gnomonkit usage show` had no meter, and a plan budget, the queue's plan ceiling and `limit-resume` had
  nothing to read.
  - The interjector ships a Claude Code mod (`hooks/plan_meter.ts`, Claude Code 2.1.287 or later). On
    each `session.measure` that moves a limit window, it hands the reading to `hooks/gk_planmeter.py`.
  - Core's status-line step (`gnomonkit meter step`) writes the same file, as a second source.
  - Both use one module, so both follow the spec's rules: the newer reading per window wins, the percent
    never goes down within one window, and a lock file guards each write, which replaces the file
    atomically.
  - The file holds only percents and reset times.

## interjector 1.40.0

- `sweep` treats an unlabelled worktree that no record claims as SAFE, provided that:
  - it is clean;
  - every commit is on the target branch;
  - no running session works in it;
  - its HEAD has not moved for a day.

  It goes to the holding area, so it can be restored, and its branch follows after the same check.
  Before this, a worktree made outside dispatch was listed for review on every sweep forever. Anything
  short of all four is still only listed, with the reason.
- `sweep` no longer lists a handoff that was delivered more than a week ago: it is the primary's now. It
  stays in the ledger, so it is never handed over twice. A pending handoff stays listed.
- `sweep --json` writes a project one way (forward slashes). A record's folder and git's path used to
  show the same project in both styles.
- `stop-finished` prints one count line for records whose session is no longer in the session list,
  instead of a skip row each. `--json` still lists them.

## interjector 1.39.0

- New `dispatch.py reconcile`: a read-only check for work that looks finished but was never closed out.
  It covers every project dispatch has sessions in, plus `--project` and `--all`. It reports:
  - green pull requests (mergeable, every check passed);
  - open issues a merged pull request names without closing them;
  - remote and local branches whose pull request merged at that head or that are in the default branch;
  - finished worktrees;
  - orphaned claims;
  - subs that ended without `done`;
  - retired primaries still open;
  - queue jobs whose folder is gone.

  Each finding names the command that settles it. A branch an open pull request uses is never reported,
  and neither is a worktree a running session works in. If the open pull requests or the session list
  can't be read, nothing is called finished and it exits 2. Its only write is `git fetch --prune`. The
  result goes to `dispatch/reconcile.json`, and findings since the last run are marked new.
- `dispatch.py poll` runs the pass every three hours (`--reconcile-every`, 0 turns it off). Whatever was
  already there at its first run is not news. New findings wake the orchestrator as one line per project,
  counted by kind.
- At session start, a project's primary gets this project's findings as counts by kind. No branch name
  or issue text is shown.

## core 1.45.0

- `gnomonkit work list` and `show` mark a claim ORPHANED when it was made on this machine by a
  session that no longer runs here, read from Claude Code's session list. `work claim --take` takes such
  a claim without a reason. Before this, a sub that ended without closing out left its item looking
  taken until the claim went stale a day later. A claim from another machine is never marked. On an
  unlabelled machine, a claim counts as made here only when the claiming session's transcript is here.
  When the session list can't be read, nothing is marked.
- core:work-items explains ORPHANED claims, `held`, and what dispatch's `done` does with an item.

## interjector 1.38.0

- A sub whose session ended without `done` (it exited, crashed, or `claude stop` ended it) is settled by
  the first stop pass that sees it. Before this, the pass skipped it as already stopped on every run, and
  its record, claim and worktree stayed open with nobody told. Now one that did not finish is handed to
  the project's primary, and the brief names its work item and how to take the claim over. Its record is
  marked `ended_undone`, the audit log gets an `ended` event, and this happens once. One that reported
  done is cleaned up as a stopped sub is. A session a restart may have ended waits for
  `orphan_grace_minutes`, so revive can still bring it back.
- Every handoff brief of a sub that held a work item names that item.
- `pr <n>` with a new pull request clears the merge (and done) recorded for the last one, so the stop
  pass does not take a sub working on its second pull request for finished.

## core 1.44.0, interjector 1.37.0

- New `dispatch.py merge <pr>`, the merge that leaves nothing behind. It refuses while open pull
  requests are stacked on the branch, saying how to retarget them, and merges with the repository's one
  allowed method (or `--method`). It deletes the remote branch, removes the local branch and its clean
  worktree (to holding, never the folder the caller runs in, never one with uncommitted changes), and
  records the merge on the sub that recorded the pull request. It lists open items the pull request
  names but did not close. A pull request merged earlier gets the same cleanup. `--dry-run` says what it
  would run.
- The merge note in every brief, the session-dispatch skill, core:ship-through-prs and core:session-close
  point at it, each leading with what a merge that leaves its branch behind costs. core:session-close
  no longer says the agent never merges, which contradicted the merge setting.

## core 1.43.0, interjector 1.36.0

- A sub's `done` checks what it leaves before marking it. It refuses (exit 2, nothing marked) while the
  sub's own work is unfinished: an open pull request it recorded (unless the merge setting is `ask`),
  uncommitted changes in a worktree it owns, or commits no open pull request carries. Each refusal says
  what to do next.
- With that finished, `done` removes the sub's merged local branch, its remote branch (unless open pull
  requests are stacked on it) and its clean worktree (to holding), whatever `dispatch.cleanup` says. The
  worktree the sub runs in, and its branch, go when it is stopped. A work item it still holds moves to
  review for the parent to close.
- `done --leaving "<why>"` is the recorded escape: the reason goes on the session record and in the audit
  log, and the unfinished items are handed to the project's primary.
- The work item a session was started on (`--work`) is kept on its session record.
- core: `gnomonkit work list --mine --json` marks each row `held` when the claim is this session's own,
  not just an item it wrote to.

## core 1.42.0

- New `gnomonkit boundary`: one line per Gnomonkit piece saying whether its data stays on this machine
  or can reach a remote (or is off, or decided by a separate tool's own settings, such as a memory
  backend's embedder), with the setting that decides it, its current value and where that value came
  from. `--json` for scripts. Read-only; it contacts nothing.

## core 1.41.0, interjector 1.35.0

- A primary past its context budget (or compaction cap) that has not handed off three prompts after
  the notice is handed off by dispatch: core's context watch runs `dispatch.py handoff --auto` from the
  handoff file the session wrote since the notice (a file with "handoff" in its name). With no such
  file it says so once and starts nothing until one exists. Subs are never handed off this way, and a
  refused hand-off is reported, not retried.
- The automatic hand-off starts one successor only, marks the old session retired without stopping
  it mid-turn (it is told in its next turn and stopped once idle), carries its subs, and sends the
  other projects' primaries a one-line note naming the new session. Notes go through the `say` grant;
  paused projects get none, and a missing grant is reported once.
- New profile key `context.auto_handoff` (default on; environment `GNOMONKIT_AUTO_HANDOFF`).
- The interjector's grant-checked note delivery is shared (`interjector.relay`) by `say` and dispatch.

## core 1.40.0, interjector 1.34.0

- `dispatch.paused_projects` is a profile key: `gnomonkit profile show` lists it and
  `gnomonkit profile set dispatch.paused_projects=a,b` sets it. A value written by hand as one
  comma-separated string still passes the check.
- `dispatch.py poll`: a session ready to resume wakes the orchestrator once per session and limit window,
  also across poll restarts (the ready sessions are kept in `poll.json`), and its line gives the owner's
  command that pauses its project.
- `dispatch.py poll --skip PROJECT` (repeat) leaves a project out of the resume line for that poll. It
  only skips; the owner's `paused_projects` still apply.

## core 1.39.0

- A new test checks every shipped `SKILL.md` against the Agent Skills format (agentskills.io):
  strict-YAML front matter with only the format's fields, a name that matches its folder, a
  description of at most 1024 characters.
- Eight core skills had an unquoted description holding ": ", which a strict YAML reader rejects;
  their descriptions are now quoted, the text unchanged.
- `docs/OTHER-AGENTS.md` says the skill folders load as they are in runtimes that read the format.

## core 1.38.0

- New `gnomonkit audit-log`: reads every area's `audit.jsonl` (dispatch, trust, usage), merges the
  records newest first and filters by `--area`, `--kind` (the record's event) and `--since` (a date or
  an age such as 7d), with `--limit` and `--json`. Read-only.

## core 1.37.0

- `gnomonkit queue list --json` gains `machine`: free memory and the floor in bytes, the heavy slots
  and how many are in use, the same numbers the text view prints.
- Each queue log record carries the job's project, priority and weight next to its times.
- New setting `queue.log_keep` (default 2000; it was a fixed 200): how many finished jobs the queue
  log keeps.
- `gnomonkit work owner list` reads several repositories at once instead of one after another.

## interjector 1.33.1

- `dispatch.py poll` reports a job ended from outside only when it ended after the poll's first run and
  its folder still exists. An old lost job, or one whose worktree was removed, no longer wakes the
  orchestrator. The first run's time is kept in `poll.json` as `since`.

## core 1.36.0

The owner queue triages itself before the owner sees it.

- An ask is settled when every pull request or work item it links (a GitHub URL, owner/name#N or #N
  in its title or its asks) has merged or closed, or when a newer open ask says it replaces it
  ("replaces #N", "supersedes owner/name#N"). A link whose state cannot be read keeps the ask open, and
  links between asks do not count.
- `gnomonkit work owner list` hides settled asks and says how many it hid; `--all` shows them with the
  reason. The JSON gains a `settled` list, and `items` holds only what still needs the owner, so
  dispatch and the board show only those.
- New `gnomonkit work owner settle` names the settled asks and why; `--apply` closes each one with a
  "Settled: ..." comment.
- Link states are cached in `$GNOMONKIT_HOME/owner/link-state.json`: merged and closed for good, open
  for ten minutes.

## interjector 1.33.0

An orchestrator's routine checks run as a script, so a quiet hour costs no model turn.

- `dispatch.py poll` checks every five minutes with no model call: the resume line (a session ready to
  resume for two polls in a row, or one whose resume was refused or failed), the heavy-job queue (a job
  waiting over an hour, a job holding a slot over two hours while others wait, a job ended from outside),
  and the owner queue (a step newly asked for, looked up every 30 minutes). It exits with one `WAKE` line
  per new finding, or at a six-hour heartbeat; run in the background, its exit wakes the session. Each
  finding is reported once. It reads only. `--once` polls one time; the intervals and limits are options.
- Paused projects never show, because the resume line already skips them (`paused_projects`).
- The session-dispatch skill tells orchestrators to watch with `poll` instead of hourly self-scheduled
  wake-ups. Answers on published pages still need a model turn; the heartbeat is the floor for reading them.

## interjector 1.32.0, core 1.35.1

Relays follow the role, not the versioned name, so a primary with running subs can hand off on time.

- `dispatch.py handoff --retire` moves every running sub of the retired session to the new session: the
  sub's record names the new parent, and each sub gets a note saying where to report from now on. The
  report lists the subs it moved. Finished subs are left alone; a dry run moves nothing. Before this, subs
  kept reporting to the old name and were treated as orphaned once their parent was retired.
- `python -m interjector say --session <project folder name>` reaches that project's running primary, so a
  relay needs no lookup of the primary's current title. A name two different folders share is refused.
- The session-dispatch skill no longer tells a primary with running subs to carry on past its budget, and
  neither do core's context-watch notice and the session-close and token-efficiency texts: running subs
  are no reason to wait.

## core 1.35.0

Planning sessions: the owner is asked about each project in turn, by voice or by typing, and the answers come
back as direction for the work. A new `planning-sessions` skill tells the orchestrator when and how to run one.

- `gnomonkit plan-session agenda` builds the agenda as JSON: per project, its open work items and their
  state, open pull requests, steps waiting on the owner, what shipped since the last session, and two to five
  questions (direction checks on items in progress, decisions on what waits, and what to build next).
  Projects come in usage-share order; paused projects come last with one question, or are left out.
- The meeting page (`skills/planning-sessions/meeting.html`) reads each question aloud and takes spoken or
  typed answers, may ask a follow-up, shows a short "what I heard" the owner can correct, then moves on; at
  the end it asks about new projects and what to start. Every voice and model feature is optional: without
  them it runs by reading and typing and says which mode it is in. Answers are saved as they are given; the
  owner can pause, skip a project or come back to one. The agenda is seeded into the page's store after
  publishing (`plan-session seed`), never written into the page.
- `gnomonkit plan-session outcome` turns the page's answers, or a plain-text meeting transcript plus the
  agenda, into per-project direction changes, new items, items to stop, new projects and what to start,
  quoting the owner's words verbatim and listing transcript lines it could not place. It prints the
  `gnomonkit work` commands that would file them and files nothing itself.
- New settings: `plan_session.projects`, `.paused_mode`, `.max_questions`, `.followups`, `.voice`, `.speak`,
  `.since_days`, `.speakers`.

## interjector 1.31.0

Work restarts by itself after a plan usage limit resets. When the 5-hour or 7-day window runs out, every
session stops mid-item and nothing prompts it again; `dispatch.py limit-resume` now does:

- It finds the background sessions dispatch started that the limit stopped: the process is up and idle, and
  the transcript's last entry is the limit message, with the window's reset time. A session at a permission
  prompt, one whose last reply asked the user something, a finished one, and one in a `paused_projects`
  folder are left alone; it never answers a prompt.
- Once that window has reset and every plan-meter window reads under `limit_resume_ceiling_pct` (default
  80), it stops the idle session and resumes it from its own folder with a short brief, keeping its own
  model and effort, after the same checks as `revive`. One per run, `limit_resume_stagger_minutes`
  (default 10) apart: primaries first, then the project's share from `gnomonkit usage allow`, then the one
  stopped longest ago.
- With no live dispatched session a run reads only the roles file; no run calls a model. The watch loop runs
  it every five minutes, and `limit-resume --install` registers a task (Windows Scheduled Task, systemd user
  timer or launchd agent) that runs it every `limit_resume_every_minutes` (default 5). `--status` says what
  the last resume did. Off with `limit_resume = false`; `--uninstall` removes the task.

## core 1.34.0, interjector 1.30.0

Heavy jobs take turns instead of starting at the same time. `gnomonkit queue run --kind test -- <command>`
waits for a turn, runs the command, always gives the turn back and keeps the command's exit code:

- A job starts when free memory, less its estimate and the estimates of jobs that just started, stays above
  the floor (`queue.floor_gb`, else `ram.commit_floor_gb`), and a heavy slot is free (`queue.heavy_slots`).
  Otherwise it waits and prints its place in line and what is ahead. The queue never stops a job.
- Turn order: `--priority`, then the project's tier, then first come. The tier is the project's share in the
  usage allocation (`gnomonkit usage allow`), so a project with a bigger share goes first and may hold more
  slots at once; a job that has waited `queue.max_wait_minutes` ranks with the top, so every project works
  through. With no shares set it is plain first come.
- Agent work (`--kind agent` or `--usage`) also waits while a plan limit window reads at or above
  `queue.plan_ceiling_pct`, from the plan meter; no reading, no wait.
- A turn whose process is gone is taken back. Every finished job is logged with its command and exit code;
  `queue list` names one that was stopped part way, and `queue rerun ID` puts it back in line.
- Every dispatch brief gains a "Heavy jobs" section telling the session to run test suites, builds,
  emulators and integration drives through the queue, and to rerun a stopped job once there is room.
  `dispatch.py list` shows what runs and waits.

## core 1.33.1

`gnomonkit mcp status` counts each copy of a server once. When a server's command is a launcher that
starts its own interpreter, and that interpreter starts a worker, status used to count three copies, so
the shared copy alone set off the "more than one copy" line. Now a matching process started by another
matching one belongs to the copy it came from, and its memory is added to that copy's total. A reused
process id never merges two copies. The "more than one copy" line now also says that a session started
before its config moved to the relay keeps its own copy until it restarts.

## core 1.33.0, interjector 1.29.0

Session dispatch applies your own folder-trust `auto` setting when it starts a session, so a new
project under a root you set to `trusted` with `auto` on can be started from your phone without a
terminal step:

- When spawn or handoff meets a repository Claude Code doesn't trust yet, it runs core's session-start
  hook for that one repository (`trust_autodiscover.py --repo FOLDER`) before refusing. The hook makes
  the same checks it makes at a session start (a `trusted` root with `auto` on governs it, it is within
  the root's reach, its `origin` owner is listed or `local_only` covers it), and the writer checks them
  all again under its lock. Every decision, trusted or declined, goes to the trust audit log by
  `dispatch`. Dispatch itself never writes Claude Code's file.
- When the hook declines, the start is refused as before, now with the reason. `--dry-run` says
  `dispatch would trust it` and writes nothing. With `auto` off, under a `per-project` or `never`
  root, or with `GNOMONKIT_TRUST_AUTO=off`, nothing changes.
- New `auto_depth` per `[[trust]]` root (1 to 6, default 1): how many plain folders down `auto` reaches,
  so `auto_depth = 2` covers `<root>/<group>/<repo>`. It never goes into hidden folders, skipped folders
  such as `node_modules`, or another repository. `gnomonkit setup security` asks for it when `auto` is
  on, and `gnomonkit trust status --json` shows it. The session-start hook and the put-back of lost keys
  follow it too.
- ONBOARDING lists the one-time terminal steps that make new projects phone-only.

## core 1.32.0, interjector 1.28.0

`dispatch.py plan tick` holds queued subs while a plan limit window runs hot, and never stops a running
session (that would expire its prompt cache). With core's limit meter on, a ready item waits while a
window's percent used is ahead of the share of the window gone by `limit_hold_margin` points (default 10),
or while its last rises show less than 1/`limit_hold_rate` (default 2) of the baseline weighted work per 1%.
Either setting at 0 turns its rule off. The reason shows on the board and as `held #N ...` in the tick's
output, and the item starts at the first tick after the window catches up or resets. Works with a weekly
window only. Core's `work plan show --json` now marks an item labelled `urgent`, which is never held.

## core 1.31.2, interjector 1.27.1

Merged branches no longer pile up, and cleanup never closes a stacked pull request:

- Every dispatch brief's Merging section tells the session to delete its own pull request's branch as it
  merges (`gh pr merge <n> --delete-branch --repo <owner/name>`), after `gh pr list --base <branch>`
  shows no open pull request targets it. Deleting a branch closes every open pull request stacked on it,
  so the session retargets its own stacked ones first and leaves the branch when anyone else's targets
  it. The ship-through-prs skill says the same.
- `dispatch.py sweep` and `close` keep a merged pull request's remote branch while open pull requests
  target it (or when gh can't say), list it as REVIEW with the count, and check again just before
  deleting.
- The interjector README's new "Who cleans up what" table says which cleanup the session does in any
  permission mode (its own branch, as it merges) and which is your one command (`dispatch.py sweep
  --apply`).

## core 1.31.1

The grants guard no longer refuses a command that only mentions Claude Code's folder-trust record or
`gnomonkit trust sync` as text. Filing a work item about folder trust, writing a brief with a
here-document or posting a PR body that names them goes through:

- The text of a `gnomonkit work` call (title, goal, notes) is text; its `--file`, `--link` and
  `--touches` values are still checked, so `--file ~/.claude.json` is refused.
- dispatch.py's `--title`, `--body`, `--command`, `--note`, `--text` and `--task` are text, so an owner
  step can carry the command the owner should run. `--body-file` is still checked.
- `gh api -f` fields are text; `-F key=@file` reads a file and is still checked.
- A here-document copied by `cat` or `tee`, or posted by gh, gnomonkit or dispatch.py, is text. Where
  it is written is still checked, so `cat > ~/.claude.json <<EOF` is refused, and a later command in the
  same call that runs, copies or otherwise uses that file (anything but reading or posting it) has the
  text read as a command line.
- A here-document piped on (`cat <<EOF | bash`), or inside a group or subshell, is now read as a command
  line, since what it feeds may run it. Before, only file names in it were checked.

Real reads and writes of the record and runs of the commands are refused as before.

## interjector 1.27.0

`dispatch.py closeout` closes out old sessions with one command, giving each project's primary a review
first. For every project with ended, finished sessions to archive, it writes a note (what would be
archived, what is kept because it left work, the worktrees and pull requests kept, the work already
handed off) and gives it to that project's running primary, or sends it on a later run when none is
running. It lists every project that has not replied. The primary replies with `closeout --reviewed`.
`closeout --apply` then archives, for the projects that replied only, exactly the sessions their note
listed, under the same rules and grant check as `archive`. `--dry-run` shows the notes and sends nothing.

## core 1.31.0

A session that needs a browser while the browser automation plugin is off for its project now says so
and gives the one command that turns it on for that project only:
`claude plugin enable <plugin> --scope local` (the untracked `.claude/settings.local.json`), then
`/reload-plugins`. It does not run the command itself. The new `browser_nudge` prompt hook fires once
per session when a prompt reads like a browser task and a plugin listed in the new `browser.plugins`
setting (default Playwright's) is installed but not enabled here; code about browsers stays quiet.
docs/RAM.md describes keeping the plugin off user-wide and on per project.

## core 1.30.0

`gnomonkit meter models` (read-only) shows which models use your limit windows. For each window and reset
the limit meter saw, it lists each model's weighted cost (list-price API-equivalent USD, from every local
transcript, main and subagents, each message once), its share of the window's cost and its estimated part
of the window's measured percent, with every figure labelled measured or estimated. Without samples the
windows are UTC weeks. It flags a model whose stretches show at least 1.5 times less work per 1% than the
other stretches of the same window: it uses the limit faster than its price suggests.

## core 1.29.0

The limit meter measures how much weighted work one percent of each plan limit window holds, on your own
machine and all the time, not only when a limit is hit:

- `gnomonkit meter step` is a status-line step. It reads the rate-limit windows Claude Code passes a
  status-line command (each window present: percent used and reset) and appends them, with the
  price-weighted use per model that the session and its subagents added since its last sample, to
  `~/.gnomonkit/limit-meter/samples.jsonl`. No transcript text is copied. It prints a short meter line,
  or nothing with `--quiet` when called from your own status-line script. A plugin can't set the status
  line, so you add it yourself; docs/LIMIT-METER.md shows how.
- `gnomonkit meter report` (read-only) pairs each rise of a window's percent with the weighted use every
  local session made in that time (main and subagents, each message once) and prints weighted work per 1%
  for each window and model, with the median as baseline and the spread. It works with a weekly window
  only, and falls back to the samples' own use where transcripts were cleaned up.
## interjector 1.26.0

- The reply check has a keep-working path for unattended work. When a session's task asks for
  unattended or overnight work (in a prompt, or in the session-dispatch brief its first prompt names)
  and a reply ends on a list of decisions, the turn is held once with a note to carry on with the
  follow-ups the task already approved and to list only the steps that need the user's hands, each
  with its exact command. Other sessions keep the report-page hold as before.
  `GNOMONKIT_REPLY_CHECK=off` still turns the whole check off.

## core 1.28.0

A shared MCP server can now tell sessions apart. `gnomonkit mcp relay` adds the calling session's
working folder and session id to every request it passes on, in `params._meta` as `gnomonkit/cwd` and
`gnomonkit/session` (the id only when the session has one), replacing any value the client sent under
those keys. When no shared copy runs and the relay starts the server for that session, the same values
arrive as `GNOMONKIT_CWD` and `GNOMONKIT_SESSION` in its environment. So a server that ranks results by
the repo you are in, or keeps a log per session, can be shared too. docs/RAM.md says how a server reads
them; the names are stable.

## core 1.27.0

`gnomonkit mcp status --candidates` lists every stdio MCP server command running more than once, which
usually means one copy per session: how many copies, their memory (counting what each copy started,
such as an npx wrapper's child), and whether `mcp.toml` already lists it for a shared copy.
`gnomonkit ram` adds one line with the total. Language servers, the relay and the shared copy itself
are not counted. Read only.

## interjector 1.25.5

`dispatch.py health` now also lists each project whose project- or local-scope install of core is
older than your user-scope one. Those installs don't follow the user-scope auto-update, so sessions in
that project quietly run the old core. Each line names the folder, both versions and the command to run
in that folder (`claude plugin update core@<marketplace> --scope project` or `--scope local`). Health
only reads Claude Code's record of installed plugins; it never updates or uninstalls anything itself.

## interjector 1.25.4

Replies sent with `python -m interjector say` reach the session they are meant for:

- `--session` now takes the 8-character id `dispatch.py list` and the board show (a unique prefix of
  the session id), or a session title, as well as a full id and `latest`. An id that matches more than
  one session is refused, not guessed.
- A note for a primary that a handoff retired goes to that project's current primary instead, and the
  note and the command's output both say it was redirected. When the project has no running primary,
  nothing is queued and the command says why. `block` and `hold` resolve the same way.

## core 1.26.3

`install-launcher` and `mcp login-task` refuse to run from an Administrator terminal on Windows. The
files such a terminal writes are owned by the Administrators group, so normal sessions could not read the
launcher, and every relay and login task using it failed with only "failed to connect". The refusal says
to run the command again from a normal terminal. `mcp status` now spots a launcher it cannot read and
prints the two repair lines (`takeown`, then `icacls`), each saying what it does.

## core 1.26.2, interjector 1.25.3

Folder trust is now read the way Claude Code itself checks it, so a dispatch dry run that says
`folder trust: accepted` is one `claude --bg` accepts. Claude Code looks a folder up by its real path
letter for letter (forward slashes on Windows, the case as on disk); Gnomonkit used to compare
case-folded and accept backslashes and trailing slashes, so an entry such as `c:/projects/x` read as
trusted here while `claude --bg`, started in `C:\projects\x`, refused it.

- `spawn`, `handoff` and their dry runs say NOT accepted for such a folder, name the entry Claude Code
  does not find, and give the fix. Inside a repository an entry for the folder or one above it up to
  the repository root counts, as it does for the CLI.
- When `claude --bg` itself refuses for workspace trust, dispatch reports a trust refusal with the
  CLI's line and the fix, instead of a generic exit code.
- `gnomonkit trust sync` (and the session-start hook) writes the key Claude Code looks up, beside any
  entry spelled another way, instead of copying the file's own drive-letter and separator style.
  `trust status` marks an entry Claude Code does not find.
- `trust status` and `trust sync` look up to three levels down through plain folders by default, so a
  repository at `<root>/group/repo` is listed and trusted. `--depth N` still looks inside repositories
  for ones nested in others. The dispatch refusal names the `trust sync --depth N` a repository needs,
  or says no scan reaches it, instead of recommending a sync that would miss it.
## interjector 1.25.2

- `dispatch.py handoff --retire` on a background primary that has already ended (stopped, finished or
  failed, with no tab open on it) now says it had already ended and that nothing was stopped. It used
  to call it a tab and ask you to close a tab that did not exist, even when the session had once been
  opened in one. It is recorded as retired, and no stop is attempted. A session still open in a tab is
  reported as a tab, as before.

## core 1.26.1

The production-impact-callout skill now also covers every command handed to the user: each one comes
with a line saying what it does and whether it is required, optional, or only needed in a named case.
Its description names "giving the user a command to run", so the skill router matches that moment.

## core 1.26.0

On Windows a program can fail to start while plenty of RAM is free, because the system has run out of
commit (the memory it has promised, backed by RAM plus the page file). `gnomonkit ram` now shows
commit used, limit and free, each process group's private commit next to its working set, the share of
commit no process accounts for, and the page file setting. It warns when free commit falls below a
floor, the new `ram.commit_floor_gb` setting (default 4 GB, 0 turns it off), and `ram --health` prints
a commit line before the primaries check and exits 1 when commit is low. Everything is read only: the
page file is never changed. docs/RAM.md says what you can do about each part.

## interjector 1.25.1

Background primaries come back after a restart again when you talk to them from a phone:

- Typing into a background primary (through Remote Control or `claude attach`) no longer records it as
  a tab. It stays a background session, marked `typed_at`, so `revive` resumes it after a restart; it
  still takes no background slot, a handoff still retires it without stopping it, and the stop-when-idle
  watcher still leaves it running. Only a session the agent list shows as an open tab counts as opened.
- Records an earlier release marked as a tab only because someone typed into them correct themselves
  (back to a background session) the next time dispatch reads the session list, and `revive` resumes
  them even before that.
- `revive` no longer resumes a sub whose recorded pull request merged, or one that sat idle or waiting
  on you since before the previous restart.
- `dispatch.py health` and `revive --dry-run` say when the logon task that runs `revive` is not
  registered, and print the one command that registers it. They never register it themselves.

## core 1.25.2, interjector 1.25.0

`stop-finished` (and so the watch loop every five minutes, and `list`) now also stops three kinds of
session that used to pile up until `gnomonkit ram --clean` was run by hand:

- a sub that ran `done` and then stopped on a permission prompt, with nothing new reaching it since;
- a primary a handoff retired but left running because you had opened it (from a phone or Remote
  Control), once it is idle, its successor is running and nothing new has reached it since the handoff;
- an idle sub that never ran `done` whose parent session is retired or gone, once it has been quiet for
  `orphan_grace_minutes` (a new `[dispatch]` setting, default 60). Its unfinished work (a dirty
  worktree, an open pull request) is handed to the project's primary, as `close` does.

A busy session, the current primary, a tab and the session running the command are never stopped, and
stopping never deletes: each session can be resumed. `gnomonkit ram --clean` no longer decides on its
own which sessions to stop; it reads `stop-finished --dry-run` and runs `stop-finished`, so the two
always agree. It also no longer misses the subs `stop-finished` would stop (it looked for the wrong row
action). Each stop's audit line and record now say which kind it was.
## core 1.25.1

The token-efficiency reference no longer quotes an unsourced percentage for how much of a long session
goes to re-reading history. It now cites Anthropic's own cost documentation: token costs scale with
context size.

## core 1.25.0

The context watch no longer takes the self-handoff on trust. Once it has told a session to hand the work
to a fresh session, it reads what the session did: the session's own `dispatch.py handoff` call and its
result, and whether dispatch recorded a successor. If the call was refused (by the permission layer or by
dispatch itself), or no session has started three prompts later, it tells you once, plainly: why (the
refusal text), where the handoff file is, and two ways to continue: type `/clear` and one line pointing
at the file, or run the given command from a terminal. After that its messages no longer promise a
hand-off. The handoff line now names the project folder when the session runs in a git worktree, and a
handoff written under context pressure is told to list at most one or two files to read, because files
read just before a compaction are re-attached after it. There is no hard stop: a prompt hook can only add
text or discard the prompt you typed, so the one plain note is the way out it gives.

## supply-chain 1.0.6

A package's GitHub repository is now recognised by the URL's host, not by "github.com" appearing
anywhere in it. Before, a PyPI project link that only mentioned that host in its path, its query or a
longer host name (such as `github.com.example.net`) could be taken as the package's repository. The URL
forms package metadata uses (https, git+https, ssh, git://, the scp-style `git@` form and the
`github:owner/name` shorthand) work as before, and an owner or name of `.` or `..` is refused. Code
scanning now covers what ships and leaves out the tests and the benchmark, whose inputs are hostile on
purpose.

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
