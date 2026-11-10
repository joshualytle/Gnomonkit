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
| Another app | `python dispatch.py board --json` (or `needs-owner list --json`) prints the same data: `owner_queue`, `sessions` (each with `owner_items`, the steps it is blocked on) and `open_work`. |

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

## The board server

    python dispatch.py board --serve [--port N]

serves the page and `/board.json` on **127.0.0.1 only** (default port 8765). Nothing is public: reach it
through your own private tunnel. Every request needs the token, the `dispatch.board_token` setting
(`GNOMONKIT_DISPATCH_BOARD_TOKEN`, 16 or more letters, digits, `-` or `_`). With none set, one is generated on
first run and kept in `board_token` next to the board; the command prints the link with it. A GET takes the
token as `?token=` or in an `X-Board-Token` header; a POST only in the header.

The page then has buttons. Per needs-you item: **Done** (`needs-owner done`) and **Copy command**. Per
session: **Message** (queued for its next step), **Attach** (shows `claude attach <id>` and the Claude-app
link when the session list gives one), and for a sub **Stop** while it runs or **Archive** once it has
ended. A **New session** form takes project, role, task, work item and host and runs `dispatch spawn`.
Each action runs the same dispatch command as at a terminal in a child process, so grants, caps and
naming apply unchanged, and each is written to the audit log (the action and its arguments, never the
token or a message's text). A value starting with `-` is refused before anything runs.

Without `--serve`, `board --html` writes the page with no script and no buttons.

## The JSON shape

`board --json` (also with `--html`) prints, and `/board.json` serves, one object. An external app may
rely on these keys; new keys may be added, none is renamed or removed without a major version.

| Key | Meaning |
|---|---|
| `generated` | seconds since 1970 when it was read |
| `error` | why the session list could not be read, else `null` |
| `counts` | `{waiting, busy, idle, ended}`: sessions per state, hosts included |
| `hidden` | `{empty, archived}`: sessions left out (`--all` shows them) |
| `sessions[]` | `key`, `name`, `kind`, `state` (`waiting`, `busy`, `idle`, `ended`), `status`, `jobState`, `waitingFor`, `pid`, `sessionId`, `id`, `cwd`, `startedAt`, `lastActivity`, `stateSince`, `repo`, `branch`, `worktree`, `dirty`, `git`, `role` (`primary`, `sub` or `null`), `parent`, `empty`, `project`, `depth`, `owner_items` (refs of the steps it is blocked on) |
| `hosts[]` | `host`, `error`, `sessions[]` (same keys, fewer), `revive_summary`, `revived`, `revive_error` |
| `owner_queue[]` | `ref`, `title`, `command`, `detail`, `url`, `blocked` (sessions blocked), `sessions` (their names), `last_asked`, `last_asked_age` |
| `open_work[]` | `repo`, `number`, `state`, `title`, `stale` |
| `loading`, `queue_error` | only from `board --serve`, which answers from its last copy of the owner queue and refreshes it in the background every 60 s (`GNOMONKIT_DISPATCH_BOARD_QUEUE_TTL` sets the seconds). `loading` is `true` until the first refresh lands, with `owner_queue` and `open_work` empty meanwhile; `queue_error` is why the last refresh failed (the previous copy is kept), else `null`. `board --json` looks the queue up itself and has neither key. |

## Archiving what finished

    python dispatch.py archive --finished [--apply]

archives every sub that reported done or whose pull request merged, whatever its age (the other rules
still hold: nothing running, nothing unfinished left behind). `board` already hides such a sub once it has
ended; archiving takes it out of the session list too.
