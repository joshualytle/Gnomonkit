# Other coding agents

Gnomonkit's enforcement (blocking hooks, the profile, dispatch, the history index) runs only in
Claude Code. This page records which other agents have hooks, so you can tell what could be ported
later, and shows how to give an agent without the plugin the guidance as an `AGENTS.md`.

## Which agents have hooks

Checked against each project's own documentation in November 2026. Event names and file locations
change between releases; treat the table as a starting point and read the agent's current docs before
relying on it.

| Agent | Hooks | Can block a tool call | Where they are configured |
|---|---|---|---|
| Claude Code | yes | yes (`PreToolUse`) | plugin `hooks.json`, `.claude/settings.json` |
| Codex CLI | yes: `PreToolUse`, `PermissionRequest`, `PostToolUse`, `UserPromptSubmit`, `SessionStart`, `Stop` and others | yes, `PreToolUse` can deny or rewrite the input; its docs call tool hooks a guardrail, not a complete enforcement boundary (hosted tools such as web search skip them) | `~/.codex/hooks.json` or `[hooks]` in `config.toml`; project `.codex/` once trusted; each hook is reviewed with `/hooks` before it runs |
| Gemini CLI | yes: `BeforeTool`, `AfterTool`, `BeforeAgent`, `BeforeModel`, `SessionStart` and others | yes, exit 2 or a JSON `deny` | `.gemini/settings.json`, `~/.gemini/settings.json` |
| Cursor | yes: `preToolUse`, `beforeShellExecution`, `beforeMCPExecution`, `beforeReadFile`, `beforeSubmitPrompt` and others | yes, for the `before*` and `preToolUse` events (exit 2 or a JSON deny); the `after*` ones only observe | `.cursor/hooks.json`, `~/.cursor/hooks.json` |
| GitHub Copilot (CLI and cloud agent; VS Code in preview) | yes: `preToolUse`, `postToolUse`, `sessionStart`, `userPromptSubmitted` and others | yes, `preToolUse` can deny | `.github/hooks/*.json`; personal `~/.copilot/hooks/*.json` (CLI) |
| Cline | yes, as SDK plugin hooks: `beforeTool`, `afterTool`, `beforeRun` and others | yes (`beforeTool` returns skip); a hook that throws or times out is ignored unless `hookErrorMode` is `throw` | a plugin's `hooks` object |
| opencode | via plugins: `tool.execute.before` and `.after`, session and permission events | yes, a plugin that throws in `tool.execute.before` stops the call | `.opencode/plugins/`, `~/.config/opencode/plugins/` or the `plugin` list in `opencode.json` |
| Devin Local (Devin Desktop, the former Windsurf agent) | yes: `PreToolUse` and others; not loaded in Restricted Mode | yes, a `PreToolUse` hook can stop a shell command | `.devin/hooks.v1.json`, user level too |

Not checked: Aider and the other agents not listed. Windsurf's own page now points at Devin's, so
whether the older Cascade hooks still exist was not confirmed.

What this means for Gnomonkit:

- Most mainstream agents now have a pre-tool hook that can deny a call, so the interlock hooks
  (destructive commands, heredocs) could be ported. Each agent has its own event names, input JSON
  and exit-code rules, so a port is one adapter per agent, not a shared file.
- None of them load a skill at the right moment the way the plugin does. A static `AGENTS.md` is the
  portable common denominator, and that is what the exporter below writes.
- Treat every hook layer as a guardrail: several of these agents say so themselves.

## Agents that read Agent Skills

Every shipped skill is a folder with a `SKILL.md` in the Agent Skills format
([agentskills.io/specification](https://agentskills.io/specification)): strict-YAML front matter with only
the format's fields, a `name` that matches its folder, and a `description` of at most 1024 characters.
`tests/test_skill_format.py` checks every one, so an agent runtime that loads that format can load the
skill folders as they are (the plugin's hooks and commands still run only in Claude Code).

## Export the rules as AGENTS.md

`AGENTS.md` is a plain Markdown file in the repository root that many agents read, with no required
fields; the file nearest the edited file wins and a chat instruction overrides it
([agents.md](https://agents.md)). Some agents need a setting to read it.

    gnomonkit export agents-md                      # writes ./AGENTS.md (summary: name + when it applies)
    gnomonkit export agents-md --full               # include each skill's whole text
    gnomonkit export agents-md --from path/to/skills  # also include another folder of <name>/SKILL.md
    gnomonkit export agents-md --stdout             # print the block, write nothing
    gnomonkit export agents-md --check              # exit 1 if the block in the file is out of date

- The generated block sits between two marker comments. An existing file keeps everything outside
  them, so hand-written rules survive a re-run; run it again after a plugin update.
- By default only the core plugin's skills are included. `--from` adds a folder, for example your
  overlay's skills. **Those are private by default: only export them into a file that stays private.**
  Never commit a file built from them to a public repository.
- The agent gets the advice only. Nothing blocks a risky command or loads a skill for it.
