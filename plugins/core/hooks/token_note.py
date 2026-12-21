#!/usr/bin/env python3
"""SessionStart hook: tell the session how to load the 1Password token inline, when the user has set op_var.

Silent unless `op_var` is set in ~/.gnomonkit/token-access.toml. It names the variable and the command; it
never reads or prints a value. Never blocks."""
from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        import gk_tokens as T
        import op_token_guard as O
        loaded = T.load()
        if not loaded.ok or not loaded.op_var:
            return 0
        note = O.session_note(loaded.op_var)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note}}))
    except Exception:  # noqa: BLE001 - a hook must never break session start
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
