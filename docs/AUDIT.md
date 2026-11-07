# Project audit

`gnomonkit audit [DIR]` is the first look at a project you have just connected. It answers three
questions and ends with a report: how is the folder laid out, which of its skills and rules belong
in your overlay instead, and do you have an overlay to put them in.

```text
gnomonkit audit [DIR] [--overlay DIR] [--report FILE] [--apply]
```

## What it reads

- Folder and file **names**, four levels deep, skipping dependency and cache folders.
- `CLAUDE.md`: its length and whether it has a routing table (a Markdown table with at least three
  rows that points at `CONTEXT.md` files or says where to go and what to read).
- `CONTEXT.md` files, as a list of where they are; numbered stage folders (`01-draft`).
- Each project skill's `SKILL.md`: the front matter's one-line description, and whether the body names
  a path inside the project or the project itself (which makes the skill project-specific).
- Hook **event names** in `.claude/settings.json`, nothing else in that file.
- File names that read like rules (`rules`, `conventions`, `playbook`, ...), and which agent-instruction
  files from other tools exist.
- Whether an overlay is connected (your personal profile pointing into one, or `--overlay`).

## What it never touches

- Files whose names look like secrets: `.env*`, keys and certificates, anything with `secret`,
  `credential` or `token` in the name. They are not opened.
- Symbolic links. They are named as skipped.
- Anything over 200 KB beyond its first 200 KB.
- The network: no GitHub call except the visibility check on an overlay before `--apply`.
- Your denylist, transcripts and memory.
- The project itself: nothing is written, moved, renamed or deleted there, ever. The report carries
  names, counts and one-line descriptions, not file contents.

## What it proposes

| Finding | Proposal |
|---|---|
| A project skill that names nothing inside the project | Copy to the overlay's `plugins/overlay/skills/` |
| A project skill that names a project path or the project | Keep here |
| A skill with no usable `SKILL.md` or description | Fix first; not moved |
| Rule-like files, agent-instruction files, project hooks | Listed; turning one into an overlay skill is your decision |
| `CLAUDE.md` past about 50 lines, or an ICM-style layout without a routing table or `CONTEXT.md` per area | Layout advice (see the `context-routing` skill) |
| No overlay | The steps to make and connect one; the audit runs none of them |

## Moving

`--apply` runs only in a terminal, lists the copies, and asks you to type `move`. An agent's shell
has no terminal, so an agent can show you the report but cannot confirm for you. It copies files into
the overlay and nothing else: it never overwrites (a skill that differs from the overlay's copy is
reported, for you to merge), never deletes the original, never commits, and refuses an overlay that is
public on GitHub.

## The report

Markdown on the screen by default. `--report FILE.html` writes a report page from the report-pages
template: the answer first, one section per skill with Move / Keep here / Talk first, and the
overlay setup as one decision. Publish it as an artifact if you want to answer from a phone.

## Skills drift

An optional module `gnomonkit_cmds/skills_drift.py` that defines `findings(project_root, overlay_root)`
returning a list of lines is called when an overlay is connected; its lines become a "Skills drift"
section. Without the module the section is absent.
