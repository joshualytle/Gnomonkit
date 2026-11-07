---
name: folder-placement
description: Activates before creating a folder outside the current repo (worktree, clone, QA data, backup, download) or anywhere at a drive root, the home folder or the projects folder.
---

# Every folder you make has one home and a label

This tends to go wrong slowly. Each session makes "just one" folder where it
is convenient: test data at the drive root, a fresh-install copy beside it, a
clone per experiment in the projects folder. Over months they pile up, none
labelled, and telling the user's own folders from an agent's leftovers becomes
a manual job.

## Where things go

| What | Where |
|---|---|
| A worktree | The project's own worktree command when it declares one (`worktrees` under PROJECT TOOLING): it may do setup the generic route does not, such as copying credentials or applying branch rules. Otherwise the harness's own worktree feature when there is one (it keeps them under `.claude/worktrees/`). By hand: `<repo>.worktrees/<task>` beside the repo, never a new sibling `<repo>-<task>`. |
| QA data, test fixtures you generate, fresh-install or backup copies, captures | The scratch root: `python make_scratch.py "<purpose>" --days N` prints a new, labelled folder there. |
| Anything a later session must rerun (generators, data modules, release scripts) | The repo. Not scratch, and not the session scratchpad: temp folders get purged. |
| Secrets | Never scratch. A private location the user named. |

The scratch root is the core plugin's `scratch_root` option, else
`GNOMONKIT_SCRATCH_ROOT`, else `~/.gnomonkit/scratch`. If a project already
names its own scratch area, use that.

A project declares these in the `tooling` table of its committed
`.claude/gnomonkit-skills.json` (`"worktrees"`, `"scratch"`); session start
shows them under PROJECT TOOLING. The never-rules below still apply to
whatever folder its command makes.

## Never

- **Never create a folder at a drive root** (`C:\`, `/`), in the home folder
  root, or directly in the projects folder unless the user asked for that
  exact path.
- **Never build a Windows path from a POSIX one by hand.** `/c/work/x`
  passed to a native tool from the wrong shell becomes `C:\c\work\x`.
- **Never leave a folder unlabelled.** If you had to make one somewhere else,
  stamp it: `python make_scratch.py --mark <folder> "<purpose>" --days N`.
  The label (`.gnomonkit-made.json`: by, purpose, created, expires, and the
  session it was made for, `--session`, default this session's id) is what
  lets `local-compare` call it safe later instead of asking the user, and
  lets the interjector's session cleanup remove it with its session.
- **A worktree carries its session too.** With the interjector installed, a
  `git worktree add` run from Bash is labelled with the session that ran it
  (in the worktree's git folder, never a file in the tree). A worktree made
  another way: `python dispatch.py label <worktree>` from session-dispatch.

When the work is done, say what you left behind and where, so the user can
answer "remove it" in the same turn.
