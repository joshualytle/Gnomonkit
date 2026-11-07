# Sessions on more than one machine

You run Claude Code on a workstation, maybe a Linux box, maybe a Mac. You want every session to behave
like an app on your phone: it keeps running when you close the window, it is there after a reboot, and you
open it from whichever device is in your hand. This page is how Gnomonkit's session dispatch gets there.
Nothing in it names a machine: your machines live in your own settings.

## 1. List your machines

In your profile (`personal.toml`), one table per machine:

```toml
[[dispatch.hosts]]
name     = "box"                              # what --host takes: letters, digits, . _ -
ssh      = "me@example.com"                   # or "ssh -p 2222 me@example.com"
dispatch = "python3 ~/.gnomonkit/dispatch.py" # the command that runs dispatch there (default: dispatch.py)
claude   = "claude"                           # the claude command there (default: claude)
start    = "~/work"                           # optional: the folder the command starts in
shell    = "posix"                            # "posix" (default) or "windows": how arguments are quoted
```

`GNOMONKIT_DISPATCH_HOSTS` takes the same list as JSON and wins over the profile. `local` is reserved for
the machine you are on. A bad entry is skipped and named, never fatal.

Requirements on each host: `ssh` login with a key or agent (dispatch runs ssh with `BatchMode=yes`, so a
password prompt fails instead of hanging), Claude Code signed in, and the interjector plugin installed so
`dispatch.py` exists there. A Remote Control server is not a transport for dispatch: it is how you open a
session (section 4), not how dispatch starts one.

## 2. Start work on a machine

```
dispatch.py spawn   PROJECT --task "..." --host box
dispatch.py handoff PROJECT --task "..." --file handoff.md --host box --retire ID
dispatch.py stop    ID --host box
```

`PROJECT` is a folder or project name **on that machine**. The command runs the same dispatch there over
ssh. The brief travels on standard input, never on a command line. The host's own checks decide: its
folder-trust levels, its orchestration grants and its session cap. Over ssh there is no terminal, so the
host's grants apply: a grant on that machine must allow the folder `start` names (or the login folder) to
start sessions in the project. Every remote start is recorded in the audit log on the machine you typed
it on (host and project, never the brief) and again by the host.

## 3. See everything, one view

`dispatch.py list` and `python -m interjector board` merge every host's `claude agents --json --all` with
the local sessions: one table with a HOST column, and the sessions waiting on you counted whichever
machine they are on. A host that cannot be reached is named on its own line and skipped. `list --host box`
asks one machine, `list --local` none. Roles are only what a title says on a remote machine (a `sub:`
title is a sub); the cap and the cleanup rules stay per machine.

## 4. Keep running, survive a reboot, open from anywhere

**Closing the window.** A background session started by dispatch (`claude --bg`) belongs to Claude Code's
own process, not to a window. A **VS Code tab is the only kind that dies with the window**. Set
`primary_client = "terminal"` (`gnomonkit setup remote on` does) so a primary is a background process with
Remote Control on, which stays up whatever you close.

**Reboot.** A restart ends every background session. `dispatch.py revive` resumes the ones dispatch
started that the restart ended. Run it at login on each machine:

| OS | `dispatch.py revive --install` writes | Notes |
|---|---|---|
| Windows | a Scheduled Task, hidden, a minute after logon | `--uninstall` removes it |
| Linux | a systemd user unit (`gnomonkit-dispatch-revive.service`) | a user unit starts at login; for boot, run `loginctl enable-linger` once |
| macOS | a launchd agent (`RunAtLoad`) in `~/Library/LaunchAgents` | `--uninstall` boots it out |

All three run the same launcher, which looks up the installed plugin's `dispatch.py` each time, so a
plugin update needs no re-install. Run `--install` on each machine itself (`--install --host` is refused).
`--dry-run` prints what would be written and run.

**What came back and what did not.** `dispatch.py revive --status` (or `--json`) prints the last run on
that machine: the summary, and one line per session it could not resume with the reason (a missing
transcript, a folder that is gone, a refused grant). `list` and the board show the same for every host
under "after the restart".

**The Claude app as the front door.** Every background primary that dispatch starts with Remote Control
on registers with it, so it is listed in the Claude app for Android, Windows and macOS, and at
`claude.ai/code`:

1. Open the Claude app and go to the Code section.
2. Pick the session by its name: the name is the title on the board (`<repo>:<task>` by default).
3. Type, approve or read; it is the same session the terminal sees.

A running primary is also reachable with `claude attach ID` on its machine (`ssh -t user@host claude attach
ID` from another). `list` prints the app route and the attach command for every running background
primary on every host. The Claude app lists sessions by name, so give machines distinct project names or
keep the board's HOST column beside it to tell two with the same title apart. Not a route: opening a
running background session in a VS Code tab (the take-over exits and a message typed there is lost).

## What this does not do

- It does not start a machine, mount a drive or sign Claude Code in.
- It does not copy projects between machines: `PROJECT` has to exist where the session runs.
- It does not widen any grant: a remote start is allowed only where that machine's grants allow it.
