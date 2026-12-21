#!/usr/bin/env python3
"""PreToolUse hook: block a Bash heredoc that carries a backslash.

WHY A HOOK AND NOT A RULE. A written rule, even a bright line ("a single
backslash, a regex, or triple quotes: write the file"), tends to be broken under
time pressure -- often by the same agent that wrote it, on a script that happened
to survive once, so the habit sticks. A rule that needs judgement to apply is a
rule that will be broken; this removes the judgement.

WHAT IT CATCHES. A Bash tool call whose command contains a heredoc (<<EOF,
<<'EOF', <<"EOF", <<-EOF) and, inside that heredoc body, a backslash or a
triple-quote. Those are the two things that get mangled between the tool call
and the interpreter -- the failure shows up as a syntax error that cannot be
true of the code you can see.

WHAT IT DELIBERATELY ALLOWS. Heredocs without escapes: commit messages, prose,
plain command lists. Backslashes OUTSIDE a heredoc (Windows paths on a command
line are fine). And any command with `# heredoc-ok:` and a reason, because a
guard with no override gets deleted the first time it is wrong.

EXIT 2 blocks the call and the message goes to the agent. Anything else lets
the call through -- including this hook crashing, because a broken guard must
not take the shell down with it.
"""

import bisect
import json
import re
import sys

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001 - no switches: the check stays on
    B = None


# An opener: << or <<- (never the <<< here-string), an optional quote, the delimiter word, the same
# quote. Text may follow on the opener line (`cat <<'EOF' > f.py`), as bash allows.
OPENER = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def heredocs(cmd: str):
    """Yield (delimiter, body) for every terminated heredoc, reading each line a bounded number of times.

    WHY NOT ONE REGEX. The first version matched `<<WORD\n(.*?)^WORD$` with re.S over the whole
    command. With many openers and no terminator (C++ `<<` streams, a pasted log, a long generated
    script) every opener scanned to the end of the text: quadratic, seconds on tens of kilobytes,
    and this hook runs before every Bash call. Here the lines that could close a heredoc are
    indexed once, and each opener finds its terminator by bisecting that index.
    """
    lines = cmd.split("\n")
    plain, dashed = {}, {}  # terminator text -> line numbers; dashed allows leading tabs (<<-)
    for k, ln in enumerate(lines):
        t = ln.rstrip()
        if WORD.fullmatch(t):
            plain.setdefault(t, []).append(k)
        t = t.lstrip("\t")
        if WORD.fullmatch(t):
            dashed.setdefault(t, []).append(k)

    i = 0
    while i < len(lines):
        found = OPENER.findall(lines[i]) if "<<" in lines[i] else []
        start = nxt = i + 1
        for dash, _quote, word in found:
            ends = (dashed if dash else plain).get(word, [])
            j = bisect.bisect_left(ends, start)
            if j == len(ends):
                continue  # unterminated: not treated as a heredoc
            yield word, "\n".join(lines[start:ends[j]])
            start = nxt = ends[j] + 1  # several heredocs on one line read their bodies in turn
        i = nxt


def _refuses(cmd: str) -> bool:
    """Whether some heredoc in the command carries a backslash or triple quotes (what the guard refuses)."""
    return any("\\" in body or '"""' in body or "'''" in body for _word, body in heredocs(cmd))


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    cmd = str((payload.get("tool_input") or {}).get("command") or "")
    if B:
        # The session's refusal (if one is pending) ends here: this call is not refused, so it recovered.
        # Only a call the guard lets through settles; a refused one returns below without reaching this.
        if "<<" not in cmd or "# heredoc-ok:" in cmd or B.level("heredoc") == "off" or not _refuses(cmd):
            B.settle("heredoc", payload.get("session_id"))
    if "<<" not in cmd:
        return 0
    if "# heredoc-ok:" in cmd:
        return 0
    lvl = B.level("heredoc") if B else "keep"
    if lvl == "off":
        return 0

    for word, body in heredocs(cmd):
        has_backslash = "\\" in body
        has_triple = '"""' in body or "'''" in body
        if has_backslash or has_triple:
            what = "a backslash" if has_backslash else "triple quotes"
            # The way out comes first: with the reason first and the route last, a session tends to
            # retry with another heredoc form, a quoted delimiter included, and is blocked again.
            text = (
                f"BLOCKED: this heredoc (<<{word}) contains {what}. Do this instead: "
                f"write the content to a file with the Write tool, then run that file "
                f"(`python <file>`, `bash <file>`, `git commit -F <file>`). Any other heredoc "
                f"form is blocked the same way, a quoted delimiter (<<'{word}') included, so "
                f"do not retry with one. Why: escapes do not reliably survive the tool-call -> "
                f"shell -> interpreter path, and the failure surfaces as a syntax error that "
                f"cannot be true of the code you wrote. (Override for a genuine exception with "
                f"`# heredoc-ok: <reason>` in the command.)")
            if B:
                text += " " + B.footer("heredoc")
            if lvl == "warn":
                print(B.warn_json(text.replace("BLOCKED", "WARNING (not blocked)", 1)))
                return 0
            if B:
                B.record("heredoc", "triple-quotes" if has_triple and not has_backslash else "backslash",
                         payload.get("session_id"), "shell", payload=payload)
            print(text, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
