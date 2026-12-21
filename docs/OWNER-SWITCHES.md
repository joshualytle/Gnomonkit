# Protected defaults, owner switches

Gnomonkit ships protections. They are defaults, not walls.

- **Protected defaults.** Out of the box an agent cannot change a limit, a grant, a trust record or a
  token list. That stops an agent raising its own ceiling, and it is the right baseline.
- **Every protection has an owner-facing switch.** The person who owns the machine can change any limit or
  setting a guard protects, from wherever they are. A phone with no terminal is a normal place to be.
  A control that exists only in a terminal is a trap: it protects the owner from nothing and stops them
  doing what they want.
- **Nothing is hard-wired against the owner.** A guard decides who may change a thing, never whether
  the owner may. The owner's proof is the board token (the phone), or typing the confirm word in a
  terminal. Both run the same code and write the same audit entry.
- **A session can never switch a protection off for itself.** Switches that loosen a guard are written only
  by the board route, which needs the token only the board server holds.
- **A guard that blocks says where the switch is.** Its message names the phone control (the board section
  that holds it), never "run this in a terminal".

## Usage limits

*The usage watch's notes.* The warning and the stop order that `usage-watch` sends each project's primary are
fixed texts, triggered only by ceilings in a file only the owner writes. The watch writes them straight to the
session's inbox and asks for no message grant: it runs from a scheduled task, with no session to ask from. It
only sends notes; it never stops a session (stop enforcement does that, with the stop grant).

From the phone board (or `gnomonkit usage ... --from-board` with the board token), the owner sets, changes
and removes: the stop line for every project or one project, a project's share, the weekly budget, and a
lift for the week. The page also shows the latest changes: when, what (old value to new), by whom
(`board`, `terminal` or `order`) and, for an order, the owner's words, with an Undo button on each.

**The orchestrator's limit orders** (they work with no step from the owner). "The orchestrator may change
usage limits on my order" gives the role, not a session id, to the live primary of the orchestrator
project, so a replaced primary keeps it. The orchestrator project comes from files only the owner writes:

1. the project the owner picked on the board, when there is a pick (by its full folder; a worktree of it
   counts as it);
2. otherwise the one project the orchestration grants (`grants.toml`) let start and message other
   projects' sessions: a grant whose `from` is that one folder, for the `claude` agent, whose `to` reaches
   other projects (spawn and message may be in separate grants). A `from` ending in `/*` or `/**`, and the
   default grant used while there is no grants file, name no project.

When the grants name no such project or more than one, or the file has a problem, no project is taken:
`usage show` and the board say why in plain words, and the board's pick is the way to name one. An agent can
write the profile, its environment and who is recorded as reporting to whom, so none of those ever names
it; the board uses the project the other primaries report to only to suggest a pick. The guard keeps agents
from writing the grants file, the switch file, session-dispatch's records (`dispatch/roles.json`) and the
usage log (`usage/audit.jsonl`), the role's and undo's inputs. The board's switch turns the orchestrator's
limit orders off (and back on). While they are on, that session
alone may run `usage budget|allow|lift|ceiling`, and only with the owner's words quoted:
`--order "<the owner's words>"`. Each change is logged with `via: order`, the session, the old and new
value and the order. On the owner's order it may set, lower, raise or remove any limit, and grant a lift.
Every change the orchestrator makes is flagged on the board until the owner presses Seen; a loosening is
flagged as one. A loosening by the terminal route is flagged too (see below). A flagged change stays listed,
however many changes follow it, until it is seen or undone. Undo and Seen
take the board token only; the switch itself (`usage orders on|off`) takes the board token, or the owner in
their own shell (no Claude session among its parents) with the confirm word. The file that holds the
switch (`usage-orders.json`) is protected like the allocation; an unreadable switch file counts as off.
Every change is logged before it is made: an order whose log row can't be written is refused, and a
write that fails after its row is marked `usage-failed` and never shown as made. Each change is a
compare-and-set under a lock beside the allocation, and undo refuses when a later change has replaced the
value it would put back. Subs and other projects' primaries are refused with the orchestrator's name, and
told to report the order to it. No refusal hands the owner a command line.

*How the caller is known.* The command finds which session runs it from process ancestry: it walks this
process's parents (each checked by start time, so a reused process id stops the walk) to the nearest one the
runtime's own session list names, and reads that session's role and project from session-dispatch's
records. The session variables are hints only: one that disagrees with the ancestry refuses the call. A
process with a Claude ancestor is an agent, never the owner at a terminal, under a pseudo-terminal or not.
A process with no Claude ancestor counts as the owner at a terminal only when its chain of parents is
unbroken, every start time known and in order, up to a known interactive root: the desktop shell
(`explorer.exe`), Windows Terminal, an ssh login, a console `login` (macOS Terminal and iTerm start one), or
an emulator such as GNOME Terminal, Konsole or xterm. A parent that is gone, pid 0 or 1, a start
time that can't be read, or a chain that ends at a service host, a scheduler, `launchd`, `init` or the
user's `systemd` makes it an agent, refused: that is where an orphaned or scheduled process ends up. A
detached `tmux` or `screen` server is not a root, since an agent can start one; inside one, use the board.
A subagent inside the orchestrator session shares its ancestry, so the guard refuses a limit
command whose tool call carries a subagent id. Which route a change took (`board`, `terminal` or `order`) is worked out inside the write path, never taken
from the caller: a call labelled `board` or `terminal` without the board token or a real terminal counts as
an order, so only the orchestrator may make it, with the owner's words. The guard keeps agents from setting
the board-action variable, reading or writing the board token file (`interjector/board_token`), rewriting
the records' role and project fields, and adopting a session as a primary of the orchestrator project from
any session but the orchestrator.

*The board token file, and the limit of guarding it.* The guard refuses the Read, Grep and Glob tools on the
token; a shell command line that names the token's folder (`interjector/`) or runs in it, unless every program
in the line only moves to, lists or measures a folder (`cd`, `ls`, `dir`, `du`, `stat`, `mkdir`,
`Get-ChildItem`, ...); and a recursive content search with no filter that spares the token (the Grep tool, a
Glob that matches it, `grep -r`, `rg`, `git grep`, `findstr /s`, `Get-ChildItem -Recurse` piped to a reader)
from the token's folder or any folder above it (the Gnomonkit home, the home folder, a drive root). Anything
else that merely names a folder above it goes through. The guard matches command text, so it stops the
ordinary and accidental reads, not a determined one: a path the text does not show (built at run time inside
an interpreter, behind `$(...)`, in a variable filled by a command, base64, a script written first), a listing
of a folder above the token piped to a reader, or a container mount of the home folder is not followed. A
text-matching hook cannot make a file unreadable to a process running as the same user; the follow-up is to
keep the token out of a plain file (#700).

*What this does and does not stop.* A sub that sets the orchestrator's session id in its environment, runs
a saved script, imports the module directly, opens a pseudo-terminal or leaves an orphaned child behind is
found by its ancestry and refused. What it can't tell apart: code running as the same user can get itself
started by the desktop shell or by an emulator window (by opening a file or a new window), or name a
program after a terminal root, and then looks like a person at a terminal. The terminal route still asks for
the word it prints to be typed back, but that is not proof. So every terminal-route change is on the board
with Undo like any other, and a terminal-route loosening is flagged there as "loosened at a terminal" until
the owner presses Seen. A session that deliberately forges a parent process, plants a fake `claude` program
ahead of the real one, or rewrites the records or the session list through a path the guard does not
recognise is likewise caught only by the audit log, which the board shows with Undo. It does not stop an agent
that writes `usage-allocation.toml` itself from a script: that is stopped only by the guard's text check,
which matches names in the tool input and shell text and is not a sandbox, exactly as before this change.
This change does not make that worse and does not fix it; closing it needs the allocation kept out of
agent-writable storage.

*Same-user residuals the guard cannot close (the token file and the owner check).* (a) A script a session runs can
write the board's token file without naming it in its command (the path is built inside the script), so a session
can choose what is in it. (b) A session that can start processes can get a command started under an accepted
terminal host (a new window of an installed terminal, an editor's terminal), so the owner-at-a-terminal check can
be forged. What the guard does cover: the file tools, and shell text that names the token file or the profile. It
is a check on names in the tool input, not a sandbox. Every token change (created, moved from the setting, rotated)
is in the board's log, so a swap is seen after the fact, not prevented.

## One caller for every role-based command

Every command that decides by role asks the same function (`gk_grants.who()`, process ancestry checked against
the runtime's session list), never a session variable, a flag or a name the caller passes: `stop` and `close`
(the session itself, one it started, any session for the orchestrator, and for the project's own primary a
session of its project), `sweep --apply` (the orchestrator or the owner; a dry run is open to all), `--session`
on `done` and `label`, `--role primary`, `--replace` and `adopt` (a sub starts subs only; replacing a session in
another project needs the orchestrator), `lessons pin|retire|reword` (the owner or the orchestrator), the
needs-owner file's name, the audit trail's requester and the `say` relay. An agent whose session can't be told
counts as a sub, and so does a process no person and no agent started (a detached or scheduled child, which a
sub can make) for every right above: it is the owner only at a proven terminal or the board's button. A scheduled
`sweep --apply` therefore needs the orchestrator to run it. Each refusal names session-dispatch's `say` to the
orchestrator as the route, never a terminal. `sweep --apply` and `lessons pin|retire|reword` are logged (who ran
it, what it did, and for a lesson its old values); a lesson change is undone with `pin --off`, `retire --undo` or by rewording
back, a sweep's folders go to the holding area and come back with `restore <batch>`, and a closed session or a
deleted branch is not undone.

*Residuals.* A program launched through the desktop shell (explorer, a launcher) and a terminal multiplexer's
server cannot be told from a person's terminal; the multiplexer is refused and the board is its route. A root
counts only when its executable sits where the system keeps programs, so a copy of `explorer.exe` or `sshd`
placed in a writable folder is no root. The system's folders are read from the machine hive of the registry,
never from an environment variable the checked process controls, and a per-user install (an editor or Git Bash under
the local app data folder) is a place a session can write, so it is not accepted as a terminal root.

Which terminal hosts count as a root (each has a test with a faked process table):

| Host | Accepted? |
|---|---|
| Windows Terminal (the Store app, under Program Files) | yes |
| The classic console host: cmd or PowerShell opened from the desktop shell (`explorer.exe` in the Windows folder) | yes |
| PowerShell 7 (`pwsh`) inside any accepted host | yes |
| VS Code or Git Bash installed for all users (under Program Files) | yes |
| VS Code or Git Bash installed for one user (under the local app data folder) | no: use a machine-wide install, or the board |
| A copy of any of these placed in a writable folder | no |

The session list is asked of the nearest Claude ancestor's own
executable, so a `claude` a script plants on PATH is not consulted. The session cap an agent is held to is
read from the user's settings file, not from its own environment (`CLAUDE_CONFIG_DIR` and `GNOMONKIT_HOME`
are guarded names), but a same-user script that relocates the Gnomonkit folder is the same as rewriting the
records through a hidden path: caught by the audit log, not prevented. The file tools (Edit, Write, MultiEdit) are refused a
change to `blocks.*` or `projects.root` in the personal profile, judged by the values the edit would change (so a
comment or an unrelated value that names them is no change), and refused any edit when the profile before or after
it does not parse (otherwise a session could break the file, change a key and repair it). The profile is matched
by its real path (the default place, the `personal_profile` option, its recorded path, `GNOMONKIT_PERSONAL_PROFILE`),
never by the file's name. `gnomonkit profile set|unset` refuses those keys to anything but the board's button (with the board's proof) or a
person at a terminal.
**What this does not stop:** a shell command that writes the profile (a redirect, `cp`, `mv`) is not matched at all:
a pattern on shell text gave false comfort and refused harmless commands, so it was removed. That is a same-user
residual, like the allocation file above. `blocks.*` switches guards off and `projects.root` says where sessions may
start projects, so a session that rewrites them by shell takes effect at the next session start and is visible in
the profile, not in a log. Other profile settings stay open.

The board token is read from its own file only. With no file, the board creates one only for the owner's own start,
and a session that starts the board is refused. That is a check on the board, not a lock on the file: see the
same-user residuals above. The link
with the token is printed only to the owner (a session that starts the board is shown the address and a line saying
the owner's own link still works). Rotating it needs no terminal: **POST /api/rotate-token** with the current token
(the owner's phone page) writes a new random token and returns the new link once; the old link stops working.
A board start with no token file by a session or a detached process is refused, and the owner's step (below) is filed
once in the owner's list with the command for this install. **The `dispatch.board_token` setting is moved to the file
only when the owner starts the board** (the one owner path, process ancestry): a setting is something a session can
write, so a session that planted a value there and then started the board gets a refusal, nothing is written, and
the step is filed. When the owner starts the board and the file is missing, the server writes the setting's value to
the file (a temporary file, then one replace), records "token moved from the setting to the file" in the audit log
without the value, and from then on reads only the file (the setting is never read again). The phone's saved link
keeps working, and the page shows a one-line "rotate the token" prompt until you rotate it once; rotating removes it.

**Every entry point decides who is asking once, and keeps the board's proof out of everything it starts.** The
dispatch script, core's command line and the board's own command line settle the caller first: they compare the
proof (`GNOMONKIT_BOARD_ACTION`, `GNOMONKIT_DISPATCH_BOARD_TOKEN`) with the token file once, keep the answer for the
life of the process, and remove both names from the environment before anything else runs. A command the board runs
still counts as the board for its own checks; an editor launch, `git` (archive), the watcher and any `claude` call
never receive it. Only the board runner hands the proof to a child, and to one command per button press.

**Rotation reaches every server, and the board's proof stays out of sessions.** Every board server checks each
request against the token file, so a rotation made through one server is honoured by all of them at once, and the
file is replaced whole (a temporary file in the same folder, then one replace), never truncated in place. The board's
proof for one button press is given to that one command only; a session the board starts (New session) is started
without it. The page has a **Rotate token** control (two presses, like the ceiling form) that moves the page to the
new link.

**Decision: a second board server.** An agent session may still start a board server when the token file exists,
because the owner's logon task and an orchestrator restarting the board after an update look the same to the
caller check as a detached process. It is shown the address only, never the link. A refusal for non-owners would
break the owner's logon start.

**Residual:** while the owner's board is down, a session could listen on the board's port and catch a link the
phone opens, and so see the token in it. Keep the board running (the logon task does this), and rotate the token
(Rotate token on the page) if the phone ever opened a link while the board was down.

**The one step that remains: the board has no token file.** It applies when the board page will not load from the
phone and the board's owner list shows "Create the board's token" (a first install of the board, or a session tried
to start it with no file). The owner list item carries the exact command for your install; the general form is:
1. At a terminal on the PC (not through a session), run
   `python <plugin folder>/skills/session-dispatch/dispatch.py board --serve`. It creates the token file (or moves the
   old `dispatch.board_token` setting into it) and prints your link with the token. A session is never shown it.
2. Open that link on the phone to pair it. If the token came from the old setting, rotate it once on the board page.
3. Mark the owner list item done. To undo, delete the token file shown in the item (the next start by you makes a new
   token) or rotate the token on the board page.
A logon task cannot be told apart from a detached process an agent started, so the board creates a token only for
you at a terminal.

## Other guards: the Switches section of the board

Every other protected switch is on the board too, in its Switches section. Each form runs core's own command
with `--from-board`, which checks the board server's token exactly as the usage limits do, and each change is
written to the switch log (`~/.gnomonkit/switches/audit.jsonl`) before it is made, with what its Undo puts
back. The board lists the latest changes with an Undo button. An Undo refuses when a later change replaced
the one it would put back, when the logged row does not validate, and when the change was already undone, so
a row an agent wrote can never become a change. The grants guard keeps agents off the commands, the
switch log and the files.

| Switch | Board form (Switches: ...) | Command it runs | Undo |
| --- | --- | --- | --- |
| Grants: add, remove | grants | `grants add ... --from-board`, `grants remove N --expect ID --from-board` | yes |
| Folder trust: trust the repositories that qualify | folder trust, Trust now | `trust sync --from-board` | no (see below) |
| Folder trust: add an origin's owner to a trusted root's owners | Folder permissions, Add ... to trusted owners | `trust owner-add --root DIR --owner NAME --from-board` | yes |
| Folder permissions monitor: stop or resume reporting a folder | Folder permissions, Ignore | `trust ignore DIR [--undo] --from-board` | `--undo` |
| Token access: allow, revoke | token access | `tokens allow ...`, `tokens revoke N --expect VAR` | yes |
| Variables dispatch hands every session | token access | `tokens session-vars add or remove NAME` | yes |
| The `op` guard's variable | token access | `tokens op-var NAME or none` | yes |
| CI-runner answers | CI runners | `ci allow DIR`, `ci deny DIR` | yes |
| The agent jobs' monthly spend cap | agent jobs' spend cap | `agent-jobs cap USD` | yes |
| Each guard with levels (keep, warn, off) | guard switches | `blocks set ID LEVEL` | yes |
| Limit orders: on (naming the orchestrator project) or off | Usage limits | `usage orders on PROJECT --from-board`, `usage orders off --from-board` | set it back on the same form |
| Undo one change, mark an order seen | Changes | `switches undo ID`, `switches seen ID` | n/a |

Each command keeps its terminal route, which asks for the confirm word, and logs which route it took
(`board`, `terminal` or `order`). The terminal route is the owner's own shell only: the command reads its
process's parents, and any Claude session among them makes it an agent, whatever console it holds. A change
whose Undo the switch log could not keep in full is refused, so nothing is logged that can't be undone. A form that removes or revokes by number also sends what it expects there,
so a list that changed since the page was drawn changes nothing.

The orchestrator session (the primary of the orchestrator project, by role) may add a grant on the owner's
order, with `grants add ... --order "<the owner's words>"` (at most 400 characters, what the log keeps). It is
decided by role alone, never by a subagent and never with the board flag; the board shows such a change as
changed by the orchestrator, with Undo, until the owner presses Seen. An order is bounded to exactly this:

- it adds a grant; it never removes one;
- `--from` is the orchestrator's own project folder, exactly (no `/*` or `/**`);
- `--to` is one existing folder directly inside the orchestrator project's parent folder (a sibling of the
  orchestrator's project), resolved with links and junctions followed: not a pattern however spelled (no `*`,
  `?` or `[`), not `same-project`, not a folder two levels down, not the parent itself, not the orchestrator's
  own folder;
- the bound is read from the grants file alone: the orchestrator project is the one the grants file names (a
  file that names none, or names another, refuses the order), and its parent is that project's parent folder.
  No profile, onboarding record, environment name or plugin option is read on this route, since a session can
  write those. A parent that is a drive root, a network share's root or the home folder refuses the order.
  The one-tap orchestrator pick under Usage limits does not name it here: the owner adds, on the board
  (Switches: grants), a grant from the orchestrator's project that may start and message sessions in another
  project;
- the actions are some of start, message, hand off and stop (`spawn`, `message`, `handoff`, `stop`);
- no `--except`, and the default agent only;
- a grants file already exists (the first one replaces the default grant, which is the owner's call);
- the projects the grants name as the orchestrator stay the same before and after.

Siblings only is the baseline. A layout whose projects sit deeper (a group folder per client, say) needs the
owner's grant on the board; widening what an order may reach would be a later owner switch.

A `Seen` whose log row can't be written is refused rather than reported as done.

Anything else is refused with the board route named. The owner on the board, or at a terminal, keeps the full
form; the owner at a terminal who passes `--order` makes the change as their own. Token access, CI answers and
the guard switches are board taps only.

Folder trust has no Undo yet. Untrusting needs a change to Claude Code's own record of trusted folders and a
list of untrusted folders the session-start hook honours, so it does not trust them again; that is a change to
the trust code and its hook, and it follows as its own item. Until then, a stricter level for that root
(`per-project` or `never`) stops Trust now and the session-start hook from trusting more there, and the hook
then forgets its record instead of putting a lost trust back; a folder already trusted stays trusted in
Claude Code's own record.

What stays as a command, and why:

1. Installing or removing a machine task (`agent-jobs install`, the RAM watch and the other scheduled tasks):
   it changes the machine itself, not a setting, so it is not a phone tap.
2. The folder-trust levels per root and the guided wizards (`setup security`, `blocks setup`): they are
   question-and-answer setups. Everything they set that guards an agent has its own form above, and the
   trust levels decide only which repositories Trust now may trust.
3. Paused projects: set from a session's chat or a file, with no board control yet.

Every other owner switch has its board route above, except the sync gate's overlay (`sync overlay set` and
`sync overlay clear`): it names where approvals come from, is kept in `~/.gnomonkit/sync/config.toml` and,
like the first board token, is changed only by a person who types the confirm word at a terminal. It is the
one place a command line is still the route; see [SYNC.md](SYNC.md).

The week picks have their own board route (`work week pick --from-board`).
