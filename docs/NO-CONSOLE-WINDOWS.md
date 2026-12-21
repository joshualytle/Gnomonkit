# No console windows from a plugin command

On Windows a program with no console of its own (a background service, a scheduled task, an interpreter
built for the GUI subsystem such as `pythonw`) gives **every console program it starts its own visible
console window**. A grandchild is no different: if a hidden command starts `git` or `gh` without the
flag, that call opens a window too. A service that polls every few minutes then covers the screen,
including a full-screen game.

## The rule

Every `subprocess.run`, `Popen`, `call`, `check_output` or `check_call` in shipped code passes

    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)

(the constant exists only on Windows; `getattr` keeps the call valid elsewhere). A call that builds its
options in a dictionary or a variable must build the flag in the same function.

A command that detaches a long-lived child uses `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, not
`DETACHED_PROCESS`: with no console at all, every program that child starts gets its own window.

## The test

`tests/test_no_console_windows.py` reads the source of every shipped plugin and fails on a subprocess
call that neither sets the flag nor sits on its `ALLOW` list. Each allow entry names the call and says
why it cannot open a window or must show one (a `ps` call on Linux, an interactive attach in the user's
own terminal). An entry that stops matching a call fails the test, so the list cannot go stale.

The flag gives the child its own hidden console, so a child with no output redirect shows its output
and prompts nowhere. A call that must print to or read from the user's terminal belongs on the allow
list, not behind the flag.

When the test fails on your new call, add the flag. Add an allow entry only for a call that really must
use the console it was started from.
