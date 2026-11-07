# Gnomonkit with Beluga

A note for [Beluga](https://github.com/kayraucklnc/beluga)'s maintainer and anyone running both.

Gnomonkit is a set of Claude Code plugins: safety hooks (a destructive-command interlock, a heredoc guard,
a sync guard), skills that fire on the situation, a memory toolkit, and a session toolkit (dispatch, a
board, handoffs). Beluga runs Claude Code agents through the Agent SDK. Because Beluga's own runs load the
user's settings (`settingSources: ['user']`), the plugins you have enabled there already run inside Beluga's
agents. This note is about what is added on top, and how to try it.

## What Gnomonkit adds on top of Beluga

- **Guardrails inside every agent.** The hooks run in each worktree agent next to Beluga's own permission
  gate; they do not replace it.
- **Skills that route by situation** (shipping, destructive actions, memory) available to each agent.
- **One session list across tools.** `dispatch list` and the board can show Beluga's workspaces beside
  Claude Code sessions, with the same four states. This is read-only today.
- **Work items as the record.** A GitHub issue holds what a task is for; Beluga's board stays the working
  state.

## Try it

1. Enable the Gnomonkit core plugin in your **user** settings (not a project's). Beluga never loads a
   project's `.claude/` settings, by design.
2. Check that its hooks will run in Beluga's agents. Use the same config folder Beluga's Claude Code uses:

   ```text
   python "<core>/gnomonkit.py" hooks active
   ```

   It exits 0 and says the hooks will run, or exits 1 and says what is missing. It only reads files.
3. To see Beluga's workspaces in dispatch, turn the backend on:

   ```text
   # environment, or in the profile: [dispatch] backends = ["beluga"]
   GNOMONKIT_DISPATCH_BACKENDS=["beluga"]
   python "<interjector>/skills/session-dispatch/dispatch.py" list
   ```

   The Beluga folder is `$BELUGA_HOME`, else `~/.beluga` (override: `GNOMONKIT_DISPATCH_BELUGA_HOME`). The
   backend reads `workspaces.json` and never writes. A workspace shows as `idle`, or `ended` once archived;
   `busy` and `waiting` need Beluga's live state, which only its daemon has. `stop` on a Beluga session is
   refused with a pointer to Beluga.

## Questions for Beluga

These would make the integration sturdier, and none is needed for the above:

- A small, documented, read-only description of each agent's state (for example a `sessions.json` the daemon
  keeps current, or a CLI like `beluga status --json`) would replace guessing from `workspaces.json`.
- The needs-you list is derived from memory. A drop folder or a documented API call to add an item from
  outside would let other tools queue a request for you in Beluga's sidebar.
- Are the files under `$BELUGA_HOME` meant to be read by other tools, and which are stable?

What this note says about Beluga was read from its source (settings in `src/agent/runtime/claude/runner.ts`,
the registry in `src/workspaces/store.ts`, the local socket in `src/ipc/protocol.ts`), not by running it, so
correct anything that has changed. Gnomonkit is provided as is; see [DISCLAIMER.md](../DISCLAIMER.md).
