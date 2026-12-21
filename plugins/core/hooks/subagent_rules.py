#!/usr/bin/env python3
"""SubagentStart and SessionStart: tell a fresh session or a subagent the heredoc format rule before it trips it.

Briefs carry the rule, yet builders and in-session subagents still write a heredoc with a backslash or triple
quotes, get refused and spend a retry. A subagent starts with only its brief, so the one line goes into the
context it is given at start (the same place the other start-of-work rules go). Nothing is blocked here, and
nothing is said when the heredoc guard is switched off.

When web search is on (gk_websearch: a provider and a key source are set), a second line tells the session or
subagent that the built-in search is the default and web_search an optional second source (`search.order`). Fails open: any error prints nothing.
"""
from __future__ import annotations

import json
import sys

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001 - no switches: the line is still worth saying
    B = None

RULE = ("Shell rule: a Bash heredoc whose text holds a backslash or triple quotes is refused (escapes do not "
        "survive the tool-call-to-shell path). Write any text with a backslash or triple quotes (a script, a "
        "commit message, a PR text, a regex) to a file with the Write tool and pass the file (`python <file>`, "
        "`git commit -F <file>`, `gh pr create --body-file <file>`); do not retry with another heredoc form.")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        payload = {}
    event = str((payload or {}).get("hook_event_name") or "SubagentStart")
    if event not in ("SubagentStart", "SessionStart"):
        return 0
    lines = [] if (B and B.level("heredoc") == "off") else [RULE]
    try:
        import gk_websearch as W
        search = W.start_rule()
    except Exception:  # noqa: BLE001 - no search line is better than no hook
        search = ""
    if search:
        lines.append(search)
    if not lines:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(lines)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
