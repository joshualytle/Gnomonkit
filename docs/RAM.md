# Memory use with many sessions

Every open session, editor window and worktree costs memory, and most of it is not the session
itself but what it starts: MCP servers, language servers, editor helpers. This page says what grows,
how to see it, and how to keep it from growing.

## See it

`gnomonkit ram` shows free memory, the biggest process groups and each Claude session's share.
`gnomonkit ram --clean` is a dry run of a cleanup (finished background sessions, orphaned language
and MCP servers); `--apply` carries it out. From a terminal it just runs; off a terminal (an agent's shell) it
also needs `--yes`, which an agent passes only when you approved that cleanup in the conversation.

## Language servers: one per worktree you are working in

An editor window opened on a worktree starts its own analysis server for each language in it (Dart's
analysis server, a TypeScript server, Pylance or pyright, and so on), and a session with a
language-server plugin can start one too. Ten worktree windows mean ten analysis servers, each
holding that worktree's whole index.

- **Open a worktree in an editor window only while you work in it**, and close the window when you
  are done. Sessions do not need an editor window on their worktree.
- **Prefer one window with several folders over one window per worktree** when you do need several:
  some language extensions share one server across a window's folders.
- **Limit analysis to open files where the extension allows it.** Examples in VS Code: the Dart
  extension's `dart.onlyAnalyzeProjectsWithOpenFiles`, Pylance's `python.analysis.diagnosticMode`
  set to `openFilesOnly`, and `typescript.tsserver.maxTsServerMemory` to cap the TypeScript server.
  Set them in the user settings so every window gets them.
- **Removing a worktree does not stop its servers.** `dispatch.py close` and `sweep` name every
  editor window and language server still running for a worktree they remove (or would remove, in a
  dry run), with its pid and the command that stops it. They never stop one themselves: close the
  editor window, which ends its servers cleanly. On Windows a server holding a file in the worktree
  makes the move to the holding area fail; the result says so, and the next sweep moves it once the
  window is closed.

## MCP servers: one shared copy instead of one per session

A stdio MCP server runs as a child of every session that has it configured, so N sessions run N
copies. For a server that keeps no per-session state, `gnomonkit mcp` runs one copy per machine:

1. List it in `~/.gnomonkit/mcp.toml` (`GNOMONKIT_HOME`), with the command that starts it:

   ```toml
   [servers.docs-search]
   command = ["python", "-m", "docs_search_server"]
   ```

2. Point the session's MCP config at the relay instead of the server, in the plugin's, overlay's or
   project's `.mcp.json`:

   ```json
   {"mcpServers": {"docs-search": {"command": "gnomonkit", "args": ["mcp", "relay", "docs-search"]}}}
   ```

   That form needs the launcher's folder on PATH (`gnomonkit install-launcher`). For a server registered
   at user scope, `gnomonkit mcp config docs-search` prints the `claude mcp add` line that runs the
   relay through the launcher by full path, which keeps working after the plugin updates.

   The relay passes each message to the shared copy when it runs, and otherwise starts the real server
   for that session as before, so nothing breaks while the shared copy is down.
3. Start the shared copy: `gnomonkit mcp serve docs-search` in a terminal, or at every login with
   `gnomonkit mcp login-task docs-search` (Windows, run it yourself in a terminal).

`gnomonkit mcp status` shows, for each listed server, whether the shared copy is up and how many copies
run; more than one while it is up means a config still starts the server directly.

The shared copy listens on 127.0.0.1 only and needs the token in `~/.gnomonkit/mcp/<name>.json`. Share
only servers that keep no per-session state: no per-session folder, login or subscriptions, and no
questions back to the client (sampling, elicitation, roots), which the shared copy does not pass on.
