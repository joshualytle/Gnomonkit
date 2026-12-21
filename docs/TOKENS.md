# Stored tokens and the 1Password guard

A service token you keep as a user-level environment variable lets sessions do work over an API. A session
that reads the variable itself is refused (or you get an approval prompt), so the work bounces back to you.
`gnomonkit tokens` gives you one place to say which projects' sessions may use which variable, and a way for
an allowed session to use it without ever reading it.

## The list

`~/.gnomonkit/token-access.toml` (`GNOMONKIT_HOME` moves it). Default deny. Only you change it, in a terminal:

```sh
gnomonkit tokens allow --var EXAMPLE_API_KEY --project <folder>      # one project
gnomonkit tokens allow --var EXAMPLE_API_KEY --project "<dir>/*"     # any folder directly under <dir>
gnomonkit tokens revoke 1                                            # remove entry 1 of `tokens list`
gnomonkit tokens list                                                # entries and settings, never a value
gnomonkit tokens check --var EXAMPLE_API_KEY --project <folder>      # would a session there be allowed?
```

Each change shows the entry, asks you to type a word shown on screen, keeps the old file as
`token-access.toml.bak` and logs the variable name (never a value) to `~/.gnomonkit/tokens/audit.jsonl`. An
agent's shell is not a terminal, so these refuse it, and the grants guard stops an agent from editing the
file or running them. `*` as a project means every project; a worktree counts as the project it was made from.

## Using a token

```sh
gnomonkit tokens run --var EXAMPLE_API_KEY -- curl -s -H "Authorization: Bearer $EXAMPLE_API_KEY" <url>
```

(Quote or escape `$VAR` so the command, not your shell, expands it.) `run` finds the variable in the
process environment, else in your Windows user-level variables (so one stored after the session started
works), puts it in that one command's environment, runs it, and prints the command's output with any copy of
the value replaced by `***`. A project that is not allowed gets:

```text
refused: ... Sessions in <project> may not read EXAMPLE_API_KEY. The owner allows it in a terminal with:
  gnomonkit tokens allow --var EXAMPLE_API_KEY --project <project>
```

The mask is a safety net, not the control: a command that encodes or splits the value gets past it. The list
is the control. Run outside a Claude Code session, by you in a terminal, nothing is checked.

## Passing a variable into every session

`gnomonkit tokens session-vars add EXAMPLE_API_KEY` (terminal) makes session-dispatch copy that variable from
your user-level variables into the environment of every session it starts or revives that lacks it. Whether
Claude Code hands a background session the starting process's environment depends on the version; where it
does not, `tokens run` still reads the user-level variable, which is why it does not rely on this.

## The `op` guard

The 1Password command line, started without its service account token, falls back to the desktop app and
asks you to approve every call. `gnomonkit tokens op-var EXAMPLE_OP_TOKEN` (terminal) names the variable
that holds your token; from then on `hooks/op_token_guard.py` refuses an `op` call in a session whose
environment lacks it, unless the command itself names it (as `gnomonkit tokens run --var EXAMPLE_OP_TOKEN --
op read ...` does), and says to run it that way. A session-start note tells every session the same.
`op --version` and `op help` pass. `tokens op-var none` turns it off; unset, it is off. The variable name
is yours: nothing in Gnomonkit names it.
