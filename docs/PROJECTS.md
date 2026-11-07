# Starting and syncing projects

`gnomonkit project` removes the hand work of starting a project: create the repository, copy the
settings of one you already have, clone it, wire the plugins, and register the labels the work-item
commands need. It mirrors a **reference repository** you choose, so every new project starts the way
your existing ones are set up.

## Settings

Nothing about you lives in the tool; it reads these from the [profile](PROFILES.md) (or the flags):

| Key | Flag | Meaning |
|---|---|---|
| `projects.reference_repo` | `--reference` | the repo (`owner/name`) to copy from |
| `projects.root` | `--root` | the folder where clones live |
| `projects.repos` | | the repos `sync --all` keeps cloned |

```
gnomonkit profile set projects.reference_repo=owner/template-app projects.root=~/code
```

## `gnomonkit project new NAME`

`NAME` is `owner/name`, or just `name` under the reference's owner. Without `--yes` it prints the
plan and creates nothing, because creating a repository is outward-facing. With `--yes` it:

1. Creates a **private** repository with `gh`.
2. Clones it under the root and pushes one empty initial commit. This is the only direct push, and it
   happens before any rule exists.
3. Copies the reference's merge settings (rebase only, linear history, delete-branch-on-merge, and
   the like), its rulesets (or, where it has none, its branch protection), and its labels, adding the
   `gk:work` labels if they are missing. Ruleset bypass lists name accounts of the reference and are
   not copied.
4. Opens a pull request, `chore/bootstrap`, that adds `CLAUDE.md` (a short generic template), the
   reference's issue templates and self-hosted CI workflows (hosted workflows are skipped), and
   `.claude/settings.json` holding only the reference's `enabledPlugins` and
   `extraKnownMarketplaces`: never its permissions or hooks.

The pull request is left for you to merge once its checks pass. Commits use your GitHub noreply
address unless the profile's `delivery.commit_email` is `any`.

When the reference enables the memory plugin, the command ends by saying to run the
`memory:integrate-memory` skill in the clone. That is a skill, not a command, so the agent runs it.

**In an agent session**, your approval of the work item that asks for the project is the approval:
the agent runs the command with `--yes`. A step that GitHub refuses, such as rulesets on a plan
without them, is reported as a warning and the rest carries on.

## `gnomonkit project sync [NAME | --all]`

- A repository that is on GitHub but not under the root is cloned there.
- An existing clone is fetched, and fast-forwarded only when it is clean and on its default branch.
  An uncommitted change or another branch means it is fetched and left alone, and the line says so.
- The reference's plugins that the clone does not enable yet are added to its untracked
  `.claude/settings.local.json`. Existing entries keep their values, and no tracked file is edited.
- `--all` does this for every repo in `projects.repos`. One failure does not stop the others; the exit
  code is 2 if any failed.

Nothing in either command deletes or overwrites a file. `--json` gives the same result for scripts.
