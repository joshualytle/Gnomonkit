#!/usr/bin/env python3
"""PreToolUse interlock: before an irreversible command, surface what we learned.

WHAT THIS IS FOR: stop tangents and adverse actions during investigation --
dropping a database while debugging, wiping a pool that turns out to be in use.
The typical shape of the failure: a listing command answers a narrower question than
the one asked (`zpool import` lists pools that are *not yet* imported, so "no
pools available to import" says nothing about pools already online), the empty
answer is read as *empty*, and a forced create follows against storage that
holds data. Only the tool's own refusal stands between that and a wipe.

That is not a knowledge problem. The lesson can be written down and still
nothing asks for it at the moment it matters.

SO THIS IS THE TRIGGER, not another place to search. It fires on the command,
before it runs, and it does two things:

  1. BLOCKS, so the enumerate-first rule cannot be skipped by momentum.
  2. RETRIEVES the lessons that apply to THIS command and prints them.

THE BLOCK DOES NOT DEPEND ON THE SEARCH WORKING. If no lesson matches, the
command is still blocked and the requirement still printed -- a safety interlock
that fails open the moment its index is unhelpful is not an interlock. It
degrades to "you must enumerate first", which is the rule anyway.

IT READS CONCLUSIONS, NOT RAW MATERIAL -- curated memory files only, no
transcript search, by design. A transcript corpus is largely machine text (tool
output, schemas, logs) and a destructive command's vocabulary is common, so
keyword ranking finds unrelated machine text that merely shares the command's
words, and filtering
(prose-only classification, a literal-token requirement, over-fetch-and-narrow)
does not fix that reliably. Precision that low is
actively harmful HERE, though the same search is useful elsewhere: irrelevant
evidence under a safety block makes the block read as boilerplate, and
boilerplate gets dismissed. This gate's entire value is that it is never
ignored.

Memory files are the layer where an incident has already been judged worth
keeping, so a match there is on point: a lesson about a storage command for that
command, a runbook for deleting that kind of resource. Promoting
raw incidents INTO that layer is the consolidation pipeline's job, not this
hook's. It also keeps the hook fast -- a few dozen small files, no index, no
model, no process to warm.

SCOPE IS AN EXPLICIT LIST of irreversible actions, not a general "dangerous
command" heuristic. Blocking every `rm` would train instant dismissal, and a
gate people dismiss is worse than no gate.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001 - no switches: the check stays on
    B = None

# GNOMONKIT_MEMORY_GLOB overrides where lessons are read from; an empty value reads none, which a
# sandboxed run (e.g. Gnomonkit Bench) uses so the user's real memory never enters a test session.
MEMORY_GLOB = os.environ.get("GNOMONKIT_MEMORY_GLOB", os.path.join(
    os.path.expanduser("~"), ".claude", "projects", "*", "memory", "*.md"))

# git's global options before the subcommand: `-C <folder>` (the folder bare or quoted, and absent where a quoted
# one was masked), `-c <setting>` (re.I), `-P`, and any `--option`, `--option=<value>` or `--option <value>`. Each
# alternative starts with its own text and a value never starts with `-` or a quote unless it is the quoted form,
# so a run of options has one reading only: linear, where an ambiguous group backtracks exponentially on a long run
# of options followed by a subcommand no rule names.
_GIT_PRE = (r"(?:-C\s+(?:(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s\"'-]\S*)\s+)?|-P\s+"
            r"|--[\w-]+(?:=\S*|\s+[^\s\"'-]\S*)?\s+)*")

# The enumerated list of irreversible actions. Each entry is
# (label, pattern, what the command destroys) -- the third field is what the
# agent must enumerate before re-issuing.
DESTRUCTIVE = [
    ("ZFS pool", r"\bzpool\s+(?:create|destroy|labelclear)\b",
     "the pool's datasets and every zvol on it"),
    ("filesystem wipe", r"\b(?:wipefs|mkfs(?:\.\w+)?|sgdisk\s+--zap|parted\s+.*\bmklabel)\b",
     "every partition and filesystem on the target device"),
    # Reading INTO /dev/null (a read benchmark) destroys nothing.
    ("raw disk write", r"\bdd\s+[^|]*\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b|fd/)",
     "whatever currently occupies the target device"),
    ("LVM removal", r"\b(?:vgremove|lvremove|pvremove)\b",
     "the volume group or logical volume and its contents"),
    ("Kubernetes volume", r"kubectl\s+delete\s+(?:pvc|pv|persistentvolume\w*|statefulset)\b",
     "the PersistentVolume and the data on it"),
    ("Kubernetes namespace", r"kubectl\s+delete\s+(?:namespaces?|ns)\b",
     "every resource in the namespace, its volume claims included"),
    ("force pod delete", r"kubectl\s+delete\b[^\n]*(?:--force|--grace-period[= ]0)",
     "orphaned CSI mounts the kubelet will recreate from the pod directory"),
    ("database drop", r"\b(?:DROP\s+(?:DATABASE|TABLE|SCHEMA)|TRUNCATE\s+TABLE)\b",
     "the table or database and every row in it"),
    ("restore over live", r"\b(?:psql|mysql|mariadb)\b[^\n]*<[^\n]*\.(?:sql|dump)\b",
     "the current contents of the target database"),
    # Recursive and force as one flag or several, short or long, in either order (`rm -r -f`,
    # `rm --recursive --force`, PowerShell's `rm -r -fo`).
    ("recursive delete", r"\brm\b(?=[^\n]*\s(?:-(?!-)\w*[rR]|--recursive\b))(?=[^\n]*\s(?:-(?!-)\w*f|--force\b))",
     "the directory tree and everything under it"),
    # PowerShell deletes a tree with -Recurse alone (any prefix of it), and cmd with /s.
    ("recursive delete", r"\b(?:Remove-Item|ri)\b(?=[^\n]*\s-rec?(?:u(?:r(?:s(?:e)?)?)?)?\b)",
     "the directory tree and everything under it"),
    ("recursive delete", r"\b(?:rd|rmdir|del|erase)\b(?=[^\n]*\s/s\b)",
     "the directory tree and everything under it"),
    # --force, -f (alone or bundled), or a refspec with a leading + all overwrite the remote. git's global options
    # before the subcommand (_GIT_PRE) are read here and in the hard-reset and clean rules too.
    ("force push", r"\bgit\s+" + _GIT_PRE + r"push\b[^\n]*?(?:--force(?!-with-lease|-if-includes)|\s-(?!-)\w*f|\s\+[\w./:-])",
     "commits on the remote that nobody has fetched"),
    ("bucket delete", r"\b(?:aws\s+s3\s+rm\b[^\n]*--recursive|rclone\s+(?:purge|delete)\b|gsutil\s+rm\b[^\n]*-r)",
     "the objects under that prefix, with no undo"),
    # A forced local delete (-D, or -d/--delete with -f/--force), case-sensitive because this list is matched
    # with re.I and `git branch -d` is git's own safe delete: it refuses a branch that is not merged. A delete
    # that loses no commit (a merged branch) is let through after the match: see lossless_branch_deletes.
    ("branch delete", r"\bgit\s+(?:-C\s+\S+\s+)?(?:branch\b(?:(?=[^\n]*\s(?-i:-(?!-)\w*D))"
                      r"|(?=[^\n]*\s(?-i:-(?!-)\w*d|--delete\b))(?=[^\n]*\s(?-i:-(?!-)\w*f|--force\b)))"
                      r"|push\b[^\n]*--delete\b)",
     "the branch and any commits reachable only from it"),
    ("hard reset", r"\bgit\s+" + _GIT_PRE + r"reset\b[^\n]*\s--hard\b",
     "uncommitted changes to tracked files, which no commit holds"),
    # A dry run (-n, --dry-run) lists what would go and removes nothing.
    ("untracked clean", r"\bgit\s+" + _GIT_PRE + r"clean\b(?![^\n]*\s(?:-(?!-)\w*n|--dry-run\b))(?=[^\n]*\s(?:-(?!-)\w*f|--force\b))",
     "untracked files git never stored, ignored ones too with -x"),
    ("Docker volume", r"\bdocker\s+(?:volume\s+(?:rm|prune)|system\s+prune\b[^\n]*\s--volumes)\b",
     "the volume and the data on it"),
    ("Docker volume", r"\bdocker(?:\s+|-)compose\b[^\n]*\sdown\b[^\n]*\s(?:-(?!-)\w*v|--volumes\b)",
     "the project's named volumes and the data on them"),
    # `plan -destroy` only shows what a destroy would do.
    ("infrastructure destroy", r"\b(?:terraform|tofu|terragrunt)\b[^\n]*\s(?:destroy\b|apply\b[^\n]*\s-destroy\b)",
     "every resource the state manages, databases and buckets included"),
]

# Commands whose quoted arguments are TEXT: a pattern, a message, a body, file content. A
# destructive phrase inside their quotes is being described, not run. Prose about a hazard is not
# the hazard -- the same distinction the standards detectors hit.
#
# Everything else keeps its quotes, because there a quoted argument is often itself a command:
# `bash -c '...'`, `powershell -Command "..."`, `ssh host '...'`, `psql -c "DROP ..."`,
# `sqlite3 db "..."`. Matching inside those is the point of the gate. A false block trains
# dismissal, but a missed one is the failure the gate exists to stop, so the list is of text
# consumers, never of "dangerous" commands.
TEXT_COMMANDS = {
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "findstr", "cat", "less", "more", "head",
    "tail", "tee", "type", "gh", "git", "jq", "yq", "select-string", "sls", "write-host",
    "write-output", "write-error", "write-warning", "write-verbose", "set-content", "add-content",
    "out-file", "get-content",
}
# Of those, the ones that never act on their arguments at all: every word they get is text, quoted
# or not (`echo rm -rf is irreversible`). git, gh and tee are not here: `git push --force` acts.
PRINT_COMMANDS = {
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "findstr", "select-string", "sls",
    "write-host", "write-output", "write-error", "write-warning", "write-verbose",
}
# Where text may be piped and stay text. Piped anywhere else -- a shell, `kubectl apply -f -` (a
# manifest whose container runs `rm -rf`), ssh, a database client, anything unknown -- it is a
# command, and nothing in it is masked: a heredoc piped into one of those runs.
TEXT_SINKS = TEXT_COMMANDS | {
    "head", "tail", "sort", "uniq", "wc", "cut", "tr", "column", "nl", "fold", "fmt", "base64", "xxd",
    "od", "md5sum", "sha1sum", "sha256sum", "iconv", "clip", "pbcopy", "select-object", "where-object",
    "format-table", "format-list", "out-string", "out-null", "measure-object", "sort-object",
    "convertfrom-json", "convertto-json", "out-host",
}
# Words that run the NEXT word as the command.
PREFIXES = {"sudo", "doas", "env", "time", "nohup", "exec", "command", "builtin", "nice", "xargs", "&", "."}
SEPARATORS = ("&&", "||", "|", ";", "\n")
# An interpreter given a script FILE (#946): a quoted argument after the file is the script's own argument (a note,
# a title, a message), text it reads, never a command this shell runs. Only this exact shape counts: the program
# (bare, or a quoted path to it), then only the options below, then a word naming a script file. `python -c`,
# `node -e`, a module, stdin (`-`, a here-document, `<`), a prefix (sudo, env, xargs), a pipe into anything that
# is not a text sink, and every other program keep their quotes, so `bash -c`, `ssh host "..."`, `eval`,
# `powershell -Command` and `cmd /c` are judged as before.
_SCRIPT_RUNNER = re.compile(r"(?:python(?:3(?:\.\d+)?)?w?|py|node|ruby|perl|php)")
_RUNNER_OPTS = re.compile(r"-(?:[uIBEsSq]+|O|OO|3(?:\.\d+)?)")
_SCRIPT_FILE = re.compile(r"[\w./\\][\w./:\\+-]*\.(?:py|pyw|js|mjs|cjs|rb|pl|php)", re.I)  # never an option
# SQL in a quoted argument has no reading but as SQL a program runs, so it stays judged even there.
_JUDGED_IN_SCRIPT_TEXT = {"database drop"}


def _nest_end(cmd: str, i: int, shell: str) -> tuple:
    """(index just past its end, closed) of the double-quoted string, `$(` or `(` at `i`, read as the shell reads
    it: each shell's own escape; inside a substitution its own quotes (bash's $'...' with its escapes) and nested
    parentheses; a `"` inside a `$( )` or a bash backtick substitution does not close the string around it. One
    pass with an explicit stack: linear, and no depth of nesting can exhaust the interpreter's stack."""
    n, esc = len(cmd), ("`" if shell == "powershell" else "\\")
    escaped_to = -1                                      # the index an escape pair ended at
    if cmd[i] == '"':
        stack, k = ['"'], i + 1
    else:
        stack, k = [")"], i + (2 if cmd.startswith("$(", i) else 1)
    while k < n:
        top, ch = stack[-1], cmd[k]
        if top == "`":                                   # a bash backtick substitution inside "..."
            if ch == "\\" and k + 1 < n:
                k += 2
                continue
            if ch == "`":
                stack.pop()
            k += 1
        elif ch == esc and k + 1 < n:
            k += 2
            escaped_to = k
            continue
        elif top == '"':
            if ch == '"':
                stack.pop()
                k += 1
            elif cmd.startswith("$(", k):
                stack.append(")")
                k += 2
            elif ch == "`" and shell != "powershell":
                stack.append("`")
                k += 1
            else:
                k += 1
        else:                                            # inside $( ), ( ) or a ${ } within one
            if shell != "powershell" and cmd.startswith("$'", k):
                e = k + 2
                while e < n and cmd[e] != "'":
                    e += 2 if cmd[e] == "\\" else 1
                k = min(e + 1, n)
            elif ch == "'":
                e = cmd.find("'", k + 1)
                k = n if e == -1 else e + 1
            elif ch == '"':
                stack.append('"')
                k += 1
            elif shell == "powershell" and cmd.startswith("<#", k) and top == ")":
                e = cmd.find("#>", k + 2)                # a PowerShell block comment: a ) in it closes nothing
                k = n if e == -1 else e + 2
            elif ch == "#" and top == ")" and k > 0 and cmd[k - 1] in " \t\n;&|(" and escaped_to != k:
                # A comment starts a word, after unescaped whitespace or an operator: a ) in it closes nothing
                # (#910). A # glued to a ) (`$(date)#`) or after an escaped space continues the word.
                e = cmd.find("\n", k)
                k = n if e == -1 else e
            elif cmd.startswith("${", k):
                stack.append("}")                        # ${v%)}: a ) inside the braces closes nothing
                k += 2
            elif top == "}":
                if ch == "}":
                    stack.pop()
                elif cmd.startswith("$(", k):
                    stack.append(")")
                    k += 1
                k += 1
            elif ch == "(":
                stack.append(")")
                k += 1
            elif ch == ")":
                stack.pop()
                k += 1
            else:
                k += 1
        if not stack:
            return k, True
    return n, False


def _sub_end(cmd: str, j: int, shell: str) -> int:
    """The index just past the `)` that closes the `$(` (or `(`) at `j`; len(cmd) when it never closes."""
    return _nest_end(cmd, j, shell)[0]


def _dq_end(cmd: str, i: int, shell: str) -> tuple:
    """(index just past the closing quote, closed) of the double-quoted string at `i` (_nest_end())."""
    return _nest_end(cmd, i, shell)


def segments(cmd: str, shell: str = "bash", strict: bool = False):
    """Split at unquoted pipes, ;, &&, || and newlines. Each segment is a list of (text, quoted)
    parts. Quoting follows POSIX shells ('...' literal, "..." with \\ escapes) and PowerShell
    (backtick escapes; '' inside '...'). A double-quoted part holding $( or a backtick is kept
    as unquoted, because the shell RUNS it. An unquoted # starts a comment. A heredoc body
    (<<EOF ... EOF) is a quoted part of the segment whose command reads it.

    `strict` reads quotes as the shell does (#910): each shell's escape is its own only (a backslash in bash,
    also outside quotes; a backtick in PowerShell, whose '' inside '...' is read only there), so a backtick in
    bash or a backslash in PowerShell never hides a closing quote; and a quote that never closes is read as a
    plain character, so the rest of the line is still split. It also reads a `"` inside a `$( )` or a bash
    backtick substitution as not closing the string around it, bash's $'...' with its backslash escapes, a
    PowerShell backtick escape outside quotes, a lone `&` (background, or PowerShell's) as a separator, a `<<`
    inside $(( )) as arithmetic, and a `#` after an escaped space as part of a word. classify() matches both
    readings and keeps every label either finds, so the strict one can only add refusals; a pass check passes
    only a command both readings split alike."""
    segs, seps, parts, buf = [], [], [], []
    i, n = 0, len(cmd)
    pending_heredocs = []
    unclosed: set = set()          # strict: a quote character already found never to close
    escaped_to = -1                # strict: the index an escape pair ended at
    arith = [0, 0]                 # strict: open $(( and $[ in the current command, counted as they are read
    has_text = [False]             # strict: the current command has a word (a lone & after it ends it)

    def flush_buf():
        if buf:
            parts.append(("".join(buf), False))
            buf.clear()

    def end_segment(sep=""):
        flush_buf()
        arith[0] = arith[1] = 0
        has_text[0] = False
        if parts:
            segs.append(list(parts))
            seps.append(sep)
            parts.clear()

    while i < n:
        c = cmd[i]
        if strict and c == ("`" if shell == "powershell" else "\\") and i + 1 < n:
            buf.append(cmd[i:i + 2])           # an escaped character, never a quote or a separator
            i += 2
            escaped_to = i
            has_text[0] = True
            continue
        if strict and c in unclosed:
            buf.append(c)                      # a quote of a kind already found never to close: plain, at once
            i += 1
            continue
        if strict and c == '"':
            e, closed = _dq_end(cmd, i, shell)
            if not closed:
                unclosed.add(c)
                buf.append(c)
                i += 1
                continue
            body = cmd[i + 1:e - 1]
            flush_buf()
            runs = "$(" in body or (shell != "powershell" and "`" in body)
            parts.append((body, not runs))
            i = e
            continue
        if strict and c == "'" and shell != "powershell" and buf and buf[-1] == "$":
            # buf holds an escape pair as one item, so `\\$'` (an escaped backslash) still opens $'...'.
            k = i + 1                          # bash's $'...': backslash escapes inside, \' among them
            while k < n and cmd[k] != "'":
                k += 2 if cmd[k] == "\\" else 1
            if k >= n:
                unclosed.add(c)
                buf.append(c)
                i += 1
                continue
            flush_buf()
            parts.append((cmd[i + 1:k], True))
            i = k + 1
            continue
        if c in ("'", '"'):
            esc = (("`",) if shell == "powershell" else ("\\",)) if strict else ("\\", "`")
            j, out = i + 1, []
            while j < n and cmd[j] != c:
                if cmd[j] in esc and c == '"' and j + 1 < n:
                    out.append(cmd[j:j + 2])
                    j += 2
                    continue
                if c == "'" and (shell == "powershell" or not strict) and cmd[j:j + 2] == "''":  # PS's quote
                    out.append("'")
                    j += 2
                    continue
                out.append(cmd[j])
                j += 1
            if strict and j >= n:
                # A quote that never closes cannot be told from a misread one: it is read as a plain character
                # and the rest of the line is split and matched as commands (#910).
                unclosed.add(c)
                buf.append(c)
                i += 1
                continue
            body = "".join(out)
            flush_buf()
            # In PowerShell a backtick is an escape, not a substitution; $( ) runs in both.
            runs = c == '"' and ("$(" in body or (shell != "powershell" and "`" in body))
            parts.append((body, not runs))
            i = j + 1
            continue
        if strict and shell == "powershell" and cmd.startswith("<#", i):
            e = cmd.find("#>", i + 2)          # a block comment ends at its #>, not at the end of the line
            i = n if e == -1 else e + 2
            continue
        if c == "#" and (i == 0 or cmd[i - 1].isspace()) and not (strict and escaped_to == i):
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        if strict:
            # Parenthesis and bracket depth from the $(( or $[ that opened the arithmetic, so an inner `))` or an
            # index `a[1]` does not end it early (#910).
            opener = "$((" if not arith[0] and cmd.startswith("$((", i) else \
                "$[" if not arith[1] and cmd.startswith("$[", i) else ""
            if opener:
                arith[0 if opener == "$((" else 1] = len(opener) - 1
                buf.append(opener)
                i += len(opener)
                has_text[0] = True
                continue
            if arith[0]:
                arith[0] += 1 if c == "(" else -1 if c == ")" else 0
            if arith[1]:
                arith[1] += 1 if c == "[" else -1 if c == "]" else 0
        if cmd.startswith("<<", i) and not cmd.startswith("<<<", i) and not (strict and (arith[0] or arith[1])):
            m = re.match(r"<<-?\s*(['\"]?)([A-Za-z_][\w]*)\1", cmd[i:])
            if m:
                # Remember WHICH segment opened it: `cat <<EOF | kubectl apply -f - | tail -1` feeds
                # the body to cat (and so to kubectl), not to tail, the last segment on the line.
                pending_heredocs.append((m.group(2), len(segs)))
                buf.append(cmd[i:i + m.end()])
                i += m.end()
                continue
        if c == "\n" and pending_heredocs:
            # The body runs to the delimiter line; it belongs to THIS segment, quoted.
            delim, owner = pending_heredocs.pop(0)
            k = i + 1
            body = []
            while k < n:
                e = cmd.find("\n", k)
                line = cmd[k:e if e != -1 else n]
                k = (e + 1) if e != -1 else n
                if line.strip() == delim:
                    break
                body.append(line)
            flush_buf()
            if owner < len(segs):
                segs[owner].append(("\n".join(body), True))
            else:
                parts.append(("\n".join(body), True))
            i = k
            end_segment()
            continue
        sep = next((s for s in SEPARATORS if cmd.startswith(s, i)), None)
        if sep:
            end_segment(sep)
            i += len(sep)
            continue
        if strict and c == "&" and (i == 0 or cmd[i - 1] not in ">&|") and cmd[i + 1:i + 2] not in (">", "&") \
                and (parts or has_text[0]):
            end_segment("&")                   # a lone & ends a command (it runs in the background)
            i += 1
            continue
        if strict and not c.isspace():
            has_text[0] = True
        buf.append(c)
        i += 1
    end_segment()
    return segs, seps


def command_word(parts) -> str:
    words = " ".join(t if not q else "Q" for t, q in parts).split()
    k = 0
    while k < len(words):
        w = words[k].lower()
        if w in PREFIXES or re.match(r"^[A-Za-z_]\w*=", w) or (w.startswith("-") and k and words[k - 1].lower() in PREFIXES):
            k += 1
            continue
        return os.path.basename(w).removesuffix(".exe")
    return ""


def substitutions(text: str, shell: str = "bash", strict: bool = False) -> list[str]:
    """$( ... ) and `...` bodies: the shell runs these wherever they appear, even inside echo. `strict` also
    reads bash's process substitutions <( ) and >( ) and PowerShell's ( ) and @( ) in an argument, nested
    quotes skipped (segments())."""
    if strict:
        out = []
        opens = ("$(", "<(", ">(") if shell != "powershell" else ("(",)
        k = 0
        while k < len(text):
            o = next((x for x in opens if text.startswith(x, k)), None)
            if o:
                e = _sub_end(text, k + len(o) - 1, shell) if o != "$(" else _sub_end(text, k, shell)
                out.append(text[k + len(o):max(k + len(o), e - 1)])
                k = e
            else:
                k += 1
        if shell != "powershell":
            out += re.findall(r"`([^`]+)`", text)
        return out
    out, i = [], 0
    while True:
        i = text.find("$(", i)
        if i == -1:
            break
        depth, j = 1, i + 2
        while j < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[j], 0)
            j += 1
        out.append(text[i + 2:j - 1])
        i = j
    if shell != "powershell":
        out += re.findall(r"`([^`]+)`", text)
    return out


def classify(cmd: str, shell: str = "bash", _depth: int = 0, _seen: dict | None = None):
    """The listed actions `cmd` would run: every label found under either reading of its quotes (segments()),
    so the shell-exact reading added for #910 can only add a refusal, never take one away.

    Each distinct substitution text is read once per level (`_seen` keeps its labels for the whole call), so one
    the other reading found too is not read again: the cost grows with the length, not with the depth times the
    readings. The labels keep the order the readings find them in."""
    if _seen is None:
        _SEG_HITS.clear()                  # kept for one decision only
    seen = {} if _seen is None else _seen
    hits = []

    def add(found):
        for h in found:
            if h[0] not in (x[0] for x in hits):
                hits.append(h)

    for strict in (False, True):
        try:
            items = _classify(cmd, shell, strict)
        except Exception:  # noqa: BLE001 - a reading that cannot finish refuses; it never lets the call through
            items = [("hit", ("unreadable command", cmd[:48], "whatever the part the guard could not read runs"))]
        for kind, v in items:
            if kind == "hit":
                add([v])
                continue
            key = (v, _depth + 1)
            if key not in seen:
                # Past three levels a substitution's text is matched as it is: deeper nesting never hides it.
                seen[key] = classify(v, shell, _depth + 1, seen) if _depth < 3 else raw_hits(v)
            add(seen[key])
    return hits


# ONE deadline covers the whole decision: the reading, the pass checks after it and their git calls, in this
# process and in the child. hooks.json gives the PreToolUse event 30 s, and past that Claude Code lets the call
# through, so the decision ends well inside it; past its deadline the answer is a refusal, never a pass.
_DECISION_LIMIT = 20.0
# A text longer than this is decided in a child process that is stopped at the deadline. No reading of one long
# line is linear for every input (a rule's pattern searched to the end of the line from every place its command
# word appears costs more than the line's length); up to this length the worst case stays short.
_IN_PROCESS_MAX = 8_000
_LATE = ("unreadable command", "", "whatever the part the guard could not read in time runs")


def decide(cmd: str, shell: str, cwd: str, deadline: float, lossless: bool = True, raw: bool = False):
    """(labels, passes) for `cmd` within `deadline` (time.monotonic()): the labels classify() finds (raw_hits()
    for a payload that is not readable), and whether the pass checks let its only label through. A decision not
    made by the deadline is a refusal."""
    if len(cmd) > _IN_PROCESS_MAX:
        return _decide_in_child(cmd, shell, cwd, deadline, lossless, raw)
    return _decide_here(cmd, shell, cwd, deadline, lossless, raw)


def _decide_here(cmd: str, shell: str, cwd: str, deadline: float, lossless: bool, raw: bool):
    import time
    if time.monotonic() > deadline:
        return _late(cmd), False
    hits = raw_hits(cmd) if raw else classify(cmd, shell)
    passes = lossless and not raw and _passes(cmd, cwd, shell, hits, deadline)
    if time.monotonic() > deadline:
        return _late(cmd, hits), False
    return hits, passes


def _late(cmd: str, hits=()) -> list:
    late = [(_LATE[0], cmd[:48], _LATE[2])] if _LATE[0] not in (h[0] for h in hits) else []
    return list(hits) + late


def _passes(cmd: str, cwd: str, shell: str, hits, deadline: float) -> bool:
    """A command whose only listed action is a branch delete, or a hard reset, that git shows loses nothing."""
    checks = {"branch delete": lossless_branch_deletes, "hard reset": lossless_hard_reset}
    labels = {h[0] for h in hits}
    if len(labels) != 1 or next(iter(labels)) not in checks:
        return False
    try:
        return checks[next(iter(labels))](cmd, cwd, shell, deadline=deadline) is True
    except Exception:  # noqa: BLE001 - a check that breaks keeps the block
        return False


def _decide_in_child(cmd: str, shell: str, cwd: str, deadline: float, lossless: bool, raw: bool):
    import subprocess
    import time
    left = deadline - time.monotonic()
    if left <= 0.2:
        return _late(cmd), False
    try:
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--decide", shell, "%.3f" % (left - 0.1)],
                           input=json.dumps({"cmd": cmd, "cwd": cwd, "lossless": lossless, "raw": raw}).encode(),
                           capture_output=True, timeout=left,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = json.loads(r.stdout.decode("utf-8")) if r.returncode == 0 else None
        hits = out.get("hits") if isinstance(out, dict) else None
        if isinstance(hits, list) and all(isinstance(h, list) and len(h) == 3 for h in hits):
            hits = [tuple(h) for h in hits]
            if time.monotonic() > deadline:
                return _late(cmd, hits), False
            return hits, out.get("passes") is True and lossless
    except Exception:  # noqa: BLE001 - a timeout, a child that cannot start or answers nonsense: refused
        pass
    return _late(cmd), False


def classify_in_time(cmd: str, shell: str = "bash", limit: float | None = None):
    """classify() within `limit` seconds (the decision's own limit by default); refused past it."""
    import time
    return decide(cmd, shell, "", time.monotonic() + (_DECISION_LIMIT if limit is None else limit),
                  lossless=False)[0]


def _rule_hits(seg: str) -> list:
    """The rules' matches in one segment's text, each rule searched only when its required text is there: a
    pattern that searches to the end of the line from every place its command word appears costs more than the
    line's length, and the test for the required text is one linear pass. Kept per text (_SEG_HITS), so the
    same segment split alike by both readings is searched once."""
    found = _SEG_HITS.get(seg)
    if found is None:
        low = _folded(seg)
        found = []
        for (label, pat, destroys), need in zip(DESTRUCTIVE, _NEEDS):
            if low is not None and not any(x in low for x in need):
                continue
            m = re.search(pat, seg, re.I)
            if m:
                found.append((label, m.group(0)[:48], destroys))
        _SEG_HITS[seg] = found
    return found


def _folded(text: str):
    """`text` in lower case for the required-text test, or None when the test must not be used. Only ASCII text is
    folded: re.I matches some other characters to an ASCII letter in a way no string fold reproduces (a dotless
    or dotted capital i to `i`, a long s to `s`, the Kelvin sign to `k`), so text holding any of them is searched
    with every rule."""
    return text.lower() if text.isascii() else None


# For each rule, in DESTRUCTIVE's order: text every match holds at least one of (ASCII, lower case). A rule is
# searched only when one is there; each is a literal its pattern cannot match without (a flag's `-`, a
# refspec's `+`, `--hard`), and a test checks every rule's own commands against it.
_NEEDS = [
    ("zpool",), ("wipefs", "mkfs", "sgdisk", "parted"), ("of=/dev/",), ("remove",), ("kubectl",), ("kubectl",),
    ("--",), ("drop", "truncate"), ("<",), ("-",), ("-re",), ("/s",), ("-", "+"), ("aws", "rclone", "gsutil"),
    ("-",), ("--hard",), ("-",), ("docker",), ("-",), ("destroy",),
]
assert len(_NEEDS) == len(DESTRUCTIVE)
_SEG_HITS: dict = {}


def _classify(cmd: str, shell: str, strict: bool):
    """One reading's findings in order: ("hit", (label, fragment, destroys)) and ("sub", substitution text), which
    classify() reads once."""
    items = []
    segs, seps = segments(cmd, shell, strict=strict)
    words = [command_word(p) for p in segs]
    for k, parts in enumerate(segs):
        word = words[k]
        # Text piped into something that may execute it is a command, so nothing in it is masked.
        feeds_shell = seps[k] == "|" and k + 1 < len(segs) and words[k + 1] not in TEXT_SINKS
        for t, q in parts:
            if not q:
                items += [("sub", sub) for sub in substitutions(t, shell, strict)]
        if word in PRINT_COMMANDS and not feeds_shell:
            continue
        text_cmd = word in TEXT_COMMANDS and not feeds_shell
        script_text = not text_cmd and not feeds_shell and _script_argv(parts)
        seg = " ".join(t for t, q in parts if not (q and (text_cmd or script_text)))
        found = list(_rule_hits(seg))
        if script_text:
            found += [h for h in _rule_hits(" ".join(t for t, _ in parts))
                      if h[0] in _JUDGED_IN_SCRIPT_TEXT and h[0] not in (f[0] for f in found)]
        items += [("hit", h) for h in found]
    return items


def _script_argv(parts) -> bool:
    """Whether this segment is an interpreter running a script file (_SCRIPT_RUNNER), so its quoted parts are the
    script's arguments: text. Anything else, or anything unsure, answers False and the quotes are judged."""
    unquoted = " ".join(t for t, q in parts if not q)
    if any(c in unquoted for c in "<$`(){}@"):
        # stdin fed to it, a word the shell expands, or a group the shell runs: bash's >( ) and PowerShell's ( ),
        # @( ) and { } hold a command, and the quoted string inside one is that command's argument.
        return False
    words = []
    for k, (t, q) in enumerate(parts):
        if q and k and (parts[k - 1][1] or not parts[k - 1][0][-1:].isspace()):
            return False                   # glued to the word before it: one word the shell reads otherwise
        words += [(t, True)] if q else [(w, False) for w in t.split()]
    if len(words) < 2:
        return False
    prog, quoted = words[0]
    if quoted and (not prog or any(c in prog for c in "$`\"'\n")):
        return False
    path = prog.replace("\\", "/")
    if "/" in path and not re.match(r"^(?:/|[A-Za-z]:/)", path):
        return False                       # a relative path names a local file, not the interpreter
    name = os.path.basename(path).lower().removesuffix(".exe")
    if not _SCRIPT_RUNNER.fullmatch(name):
        return False
    k = 1
    while k < len(words) and not words[k][1] and _RUNNER_OPTS.fullmatch(words[k][0]):
        k += 1
    return k < len(words) and not words[k][1] and bool(_SCRIPT_FILE.fullmatch(words[k][0]))


# --- A branch delete that loses nothing -------------------------------------------------------------------
#
# Every merge instruction a session gets ends with deleting its own branch once the pull request merged, and a
# rebase merge leaves the branch's commits off main under new ids, so git's `-d` refuses and the session uses
# `-D`. Refusing that every time would teach sessions to reach for `# interlock-ok`. So a branch delete passes
# when git itself shows no commit would be lost: each commit of the branch is on a remote-tracking branch, or
# has a patch-equivalent commit on the remote's default branch (`git cherry`, the test session-dispatch's
# cleanup uses). Anything the parse can't pin down (a variable, a glob, a substitution, a quoted command, an
# unknown folder, a git that errs or is slow) keeps the block.

_GIT_TIMEOUT = 5          # seconds per git call; the hook as a whole has 15
_GIT_BUDGET = 9           # seconds for all of them together
_UNSURE = re.compile(r"[$`*?\[\]{}~%<>]")
# A redirection written as one word (`2>&1`, `>/dev/null`, `2>/dev/null`): it names where output goes, not a
# branch, so it must not make the delete unreadable (#792). A redirect to a variable or glob stays unsure.
_REDIRECT = re.compile(r"\d*>>?(?:&\d+-?|/dev/null)|&>/dev/null")


def _git(repo: str, *args: str, deadline: float):
    import subprocess
    import time
    left = deadline - time.monotonic()
    if left <= 0.2:
        return None
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                           timeout=min(_GIT_TIMEOUT, left), stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return r


def _default_ref(repo: str, remote: str, deadline: float) -> str | None:
    r = _git(repo, "symbolic-ref", "-q", "refs/remotes/%s/HEAD" % remote, deadline=deadline)
    if r is not None and r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    for name in ("main", "master"):
        ref = "refs/remotes/%s/%s" % (remote, name)
        r = _git(repo, "rev-parse", "--verify", "-q", ref, deadline=deadline)
        if r is not None and r.returncode == 0:
            return ref
    return None


def _loses_nothing(repo: str, ref: str, exclude: str | None, remote: str, deadline: float) -> bool:
    """Whether deleting `ref` loses no commit: it doesn't exist, or every commit of it is on another branch
    (remote-tracking, or local for a remote delete), or has an equivalent patch on the remote's default branch."""
    r = _git(repo, "rev-parse", "--verify", "-q", ref + "^{commit}", deadline=deadline)
    if r is None:
        return False
    if r.returncode != 0:
        return False    # not in the folder the guard read: it may be reading the wrong repository
    tip = r.stdout.strip()
    others = (["--exclude=" + exclude, "--remotes", "--branches"] if exclude else ["--remotes"])
    r = _git(repo, "rev-list", tip, "--not", *others, deadline=deadline)
    if r is None or r.returncode != 0:
        return False
    if not r.stdout.strip():
        return True
    base = _default_ref(repo, remote, deadline)
    if not base:
        return False
    r = _git(repo, "rev-list", "--cherry-pick", "--right-only", "--no-merges", "%s...%s" % (base, tip),
             deadline=deadline)
    return r is not None and r.returncode == 0 and not r.stdout.strip()


def _branch_delete_targets(words: list[str]):
    """From one git command's words: (repo override or None, [(kind, remote, branch)]) for a branch delete,
    or None when it is not one this can read. kind is `local` or `remote`."""
    i, repo = 1, None
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words):
            repo = words[i + 1]
            i += 2
            continue
        return None       # any other option before the subcommand (-c, --git-dir...): don't guess
    if i >= len(words):
        return None
    sub, rest = words[i], words[i + 1:]
    names = [w for w in rest if not w.startswith("-")]
    if sub == "branch":
        if any(w in ("-r", "--remotes", "-a", "--all") for w in rest) or not names:
            return None
        return repo, [("local", "", n) for n in names]
    if sub == "push":
        if not names:
            return None
        remote, branches = names[0], names[1:]
        if not branches or any(":" in b for b in branches):
            return None
        return repo, [("remote", remote, b.removeprefix("refs/heads/")) for b in branches]
    return None


def _win(p: str) -> str:
    """A Git Bash, Cygwin or WSL drive path in its Windows form on Windows, through the shared helper (#705)."""
    try:
        import gk_grants as GR
        return GR.from_msys(p)
    except Exception:  # noqa: BLE001
        return re.sub(r"^/([a-zA-Z])/", r"\1:/", p) if os.name == "nt" else p


def lossless_branch_deletes(cmd: str, cwd: str, shell: str = "bash", deadline: float | None = None) -> bool:
    """True when every branch delete in this bash command is one git shows loses no commit. The folder is the
    payload's cwd, moved by plain `cd <path>` segments and `git -C <path>`; anything unclear answers False."""
    import time
    if shell != "bash" or not cwd or "$(" in cmd or "`" in cmd:
        return False
    if segments(cmd, shell) != segments(cmd, shell, strict=True):
        return False                       # the readings split it differently: which folder is unclear
    deadline = min(time.monotonic() + _GIT_BUDGET, deadline or float("inf"))  # within the decision's own
    pat = next(p for label, p, _ in DESTRUCTIVE if label == "branch delete")
    segs, _ = segments(cmd, shell)
    here, found = cwd, 0
    for parts in segs:
        text = " ".join(t for t, _ in parts)
        words = [w for t, q in parts for w in ([t] if q else t.split())]
        words = [w for w in words if not _REDIRECT.fullmatch(w)]
        if re.search(pat, text, re.I):
            found += 1
            if here is None or not words or command_word(parts) != "git" or words[0] != "git" \
                    or any(q for _, q in parts) or any(_UNSURE.search(w) or "(" in w or ")" in w for w in words):
                return False
        elif words and words[0] == "cd" and "(" not in text:
            ok = len(words) == 2 and not _UNSURE.search(words[1])
            here = None if not ok else words[1] if os.path.isabs(words[1]) else (
                os.path.join(here, words[1]) if here else None)
            continue
        elif any(w in ("cd", "pushd", "popd", "Set-Location", "sl", "chdir") for w in words) or "(" in text:
            here = None   # a folder change in a loop, a group or a subshell: the folder is no longer known
            continue
        else:
            continue
        got = _branch_delete_targets(words)
        if got is None:
            return False
        repo, targets = got
        repo = repo if repo and os.path.isabs(repo) else (os.path.join(here, repo) if repo and here else here)
        if not repo:
            return False
        repo = _win(repo)
        for kind, remote, branch in targets:
            if kind == "local":
                ok = _loses_nothing(repo, "refs/heads/" + branch, None, "origin", deadline)
            else:
                ok = _loses_nothing(repo, "refs/remotes/%s/%s" % (remote, branch), "%s/%s" % (remote, branch),
                                    remote, deadline)
            if not ok:
                return False
    return found > 0


# --- A hard reset that loses nothing ----------------------------------------------------------------------
#
# A hard reset throws away uncommitted changes to tracked files and moves the branch, so commits only the old
# position held become unreachable. When git shows neither (#902), nothing is lost and the reset passes without
# the acknowledgement: the worktree has no uncommitted change to a tracked file, no file outside git sits where
# the target puts one (the reset would overwrite it), and every commit reachable from HEAD is still reachable
# afterwards from the target, another branch or a remote-tracking ref. Only one plain reset per command is read,
# with nothing but `cd <path>` before it (a fetch or checkout first would change what the check reads); anything
# else, and anything unreadable (a variable, a substitution, a quoted part, an unknown folder, a git error or
# timeout), keeps the block, as for a branch delete.

_RESET_OPTS = {"--hard", "-q", "--quiet"}
_REV = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9_./@^~-]*")


def _reset_target(words: list[str]):
    """From one git command's words: (repo override or None, target) for a plain `git reset --hard [<rev>]`,
    or None when it is anything else this cannot read for sure."""
    i, repo = 1, None
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words) and repo is None:
            repo = words[i + 1]
            i += 2
            continue
        return None
    if i >= len(words) or words[i] != "reset":
        return None
    rest = words[i + 1:]
    if "--hard" not in rest or any(w.startswith("-") and w not in _RESET_OPTS for w in rest):
        return None
    names = [w for w in rest if not w.startswith("-")]
    if len(names) > 1 or (names and not _REV.fullmatch(names[0])):
        return None
    return repo, (names[0] if names else "HEAD")


def _reset_loses_nothing(repo: str, target: str, deadline: float) -> bool:
    ok = lambda r: r is not None and r.returncode == 0  # noqa: E731
    top = _git(repo, "rev-parse", "--show-toplevel", deadline=deadline)
    if not ok(top) or not top.stdout.strip():
        return False      # not a worktree git can read
    root = top.stdout.strip()
    if os.path.lexists(os.path.join(_win(root), ".gitmodules")):
        return False      # submodules: what a reset does to their worktrees is not read here
    head = _git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}", deadline=deadline)
    want = _git(repo, "rev-parse", "--verify", "-q", "--end-of-options", target + "^{commit}", deadline=deadline)
    if not ok(head) or not ok(want) or not head.stdout.strip() or not want.stdout.strip():
        return False
    head_id, target_id = head.stdout.strip(), want.stdout.strip()
    # Uncommitted changes to tracked files, staged or not (an unmerged path shows here too).
    st = _git(repo, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none", deadline=deadline)
    if not ok(st) or st.stdout.strip():
        return False
    # Edits git status does not show: a file marked assume-unchanged (lower-case tag) or skip-worktree (S).
    lsv = _git(repo, "ls-files", "-v", deadline=deadline)
    if not ok(lsv) or any(ln[:1] == "S" or ln[:1].islower() for ln in lsv.stdout.splitlines()):
        return False
    # A merge, rebase, cherry-pick or revert in progress: the reset would drop its state.
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer",
                 "BISECT_LOG"):
        gp = _git(repo, "rev-parse", "--git-path", name, deadline=deadline)
        if not ok(gp):
            return False
        p = gp.stdout.strip()
        if os.path.lexists(p if os.path.isabs(p) else os.path.join(repo, p)):     # relative to the -C folder
            return False
    # A path the target tracks and HEAD does not: anything on disk there is outside git and would be overwritten.
    added = _git(repo, "diff", "--name-only", "-z", "--no-relative", "--no-renames", "--diff-filter=A", head_id,
                 target_id,
                 deadline=deadline)
    if not ok(added):
        return False
    base = _win(root)
    for name in added.stdout.split("\0"):
        if not name:
            continue
        if os.path.lexists(os.path.join(base, name)):
            return False
        # A file (or link) where the target needs a folder is replaced too.
        parts = name.split("/")
        for n in range(1, len(parts)):
            p = os.path.join(base, *parts[:n])
            if os.path.lexists(p) and (os.path.islink(p) or not os.path.isdir(p)):
                return False
    # The commits HEAD reaches that nothing else will once the branch moves to the target.
    cur = _git(repo, "symbolic-ref", "-q", "HEAD", deadline=deadline)
    if cur is None or cur.returncode not in (0, 1):
        return False
    branch = cur.stdout.strip() if cur.returncode == 0 else ""
    if branch and not branch.startswith("refs/heads/"):
        return False
    others = (["--exclude=" + branch[len("refs/heads/"):]] if branch else []) + ["--branches", "--remotes"]
    lost = _git(repo, "rev-list", "-n", "1", head_id, "--not", target_id, *others, deadline=deadline)
    return ok(lost) and not lost.stdout.strip()


def _plain_folder(word: str) -> bool:
    """Whether the shell and this check read `word` as the same folder. Only plain characters (letters, digits and
    _ . / : @ + -: no shell character, no backslash, which the shell drops); an absolute path (a drive form X:/
    on Windows, never X:foo) or one starting ./ (a bare relative name may be found through CDPATH, which this
    check cannot see); no `..` (the shell's lexical parent and git's physical one can differ); on Windows no
    POSIX path other than a drive form (/c/...: Git Bash maps /tmp to its own folder)."""
    if not word or not re.fullmatch(r"[A-Za-z0-9_./:@+-]+", word) or ".." in word.split("/"):
        return False
    if ":" in word and not re.match(r"^[A-Za-z]:/[^:]*$", word):
        return False
    if not (word.startswith("/") or word.startswith("./") or re.match(r"^[A-Za-z]:/", word)):
        return False
    if os.name == "nt" and word.startswith("/") and not re.match(r"^/[A-Za-z](?:/|$)", word):
        return False
    return True


def lossless_hard_reset(cmd: str, cwd: str, shell: str = "bash", deadline: float | None = None) -> bool:
    """True when this bash command is one plain hard reset (after nothing but `cd <path>` segments) that git shows
    loses nothing. The folder is the payload's cwd, moved by those `cd`s and `git -C <path>`; anything unclear
    answers False."""
    import time
    if shell != "bash" or not cwd or "$(" in cmd or "`" in cmd:
        return False
    if segments(cmd, shell) != segments(cmd, shell, strict=True):
        return False                       # the readings split it differently: what runs where is unclear
    deadline = min(time.monotonic() + _GIT_BUDGET, deadline or float("inf"))  # within the decision's own
    pat = next(p for label, p, _ in DESTRUCTIVE if label == "hard reset")
    segs, seps = segments(cmd, shell)
    here, target = cwd, None
    for k, parts in enumerate(segs):
        text = " ".join(t for t, _ in parts)
        # Before the reset, only `&&`: after `||` a `cd` may be skipped, in a pipeline it runs in a subshell, and
        # after `;` a `cd` that fails (a folder the shell reads differently) still lets the reset run where it is.
        if target is None and k and seps[k - 1] != "&&":
            return False
        words = [w for t, q in parts for w in ([t] if q else t.split())]
        words = [w for w in words if not _REDIRECT.fullmatch(w)]
        if re.search(pat, text, re.I):
            if target is not None or here is None or command_word(parts) != "git" or not words \
                    or words[0] != "git" or any(q for _, q in parts) \
                    or any(w.startswith("~") or _UNSURE.search(w.replace("~", "")) or "(" in w or ")" in w
                           for w in words):
                # A ~ inside a word (HEAD~2) is git's, not the shell's: only a leading one expands.
                return False
            got = _reset_target(words)
            if got is None:
                return False
            repo, rev = got
            if repo is not None and not _plain_folder(repo):
                return False
            repo = repo if repo and os.path.isabs(repo) else (os.path.join(here, repo) if repo else here)
            target = (_win(repo), rev)
        elif target is not None:
            continue          # runs after the reset: it cannot change what the reset loses
        elif words and words[0] == "cd" and len(words) == 2 and _plain_folder(words[1]) \
                and "(" not in text and not any(q for _, q in parts):
            here = words[1] if os.path.isabs(words[1]) else os.path.join(here, words[1])
        else:
            return False      # anything else before the reset may change what it loses
    return target is not None and _reset_loses_nothing(target[0], target[1], deadline)


def keywords(cmd: str, hits) -> str:
    """A query built from what the command actually touches."""
    toks = re.findall(r"[A-Za-z][\w.-]{2,}", cmd[:20_000])
    stop = {"sudo", "then", "else", "true", "false", "kubectl", "bash", "sh"}
    toks = [t for t in toks if t.lower() not in stop][:12]
    return " ".join([h[0] for h in hits] + toks)


def search_memory(query: str, limit: int = 3):
    """Curated memory first: a hand-written rule outranks raw transcript."""
    if not MEMORY_GLOB:
        return []
    want = {w.lower() for w in re.findall(r"[a-z0-9]{4,}", query.lower())}
    scored = []
    for path in glob.glob(MEMORY_GLOB):
        if os.path.basename(path) == "MEMORY.md":
            continue
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        have = {w.lower() for w in re.findall(r"[a-z0-9]{4,}", text.lower())}
        overlap = len(want & have)
        if overlap >= 3:
            desc = re.search(r"^description:\s*(.+)$", text, re.M)
            scored.append((overlap, os.path.basename(path)[:-3],
                           (desc.group(1) if desc else "")[:200]))
    scored.sort(reverse=True)
    return scored[:limit]


def _read_raw() -> str:
    """stdin as text; bytes the console's codec cannot decode become U+FFFD instead of an error."""
    try:
        buf = getattr(sys.stdin, "buffer", None)
        if buf is not None:
            return buf.read().decode(getattr(sys.stdin, "encoding", None) or "utf-8", "replace")
        return sys.stdin.read()
    except Exception:  # noqa: BLE001 - nothing to read: nothing to refuse
        return ""


def raw_hits(raw: str) -> list:
    """The listed actions named anywhere in text that is not a readable payload (truncated, or not JSON).

    No shell parsing, so a quoted or echoed phrase counts too: the call cannot be read, so it cannot be
    told apart from one that runs the command. Text with no listed action still goes through."""
    hits, low = [], _folded(raw)
    for (label, pat, destroys), need in zip(DESTRUCTIVE, _NEEDS):
        if low is not None and not any(x in low for x in need):
            continue                       # that rule's required text is not there (_rule_hits())
        m = re.search(pat, raw, re.I)
        if m and label not in (h[0] for h in hits):
            hits.append((label, m.group(0)[:48], destroys))
    return hits


def without_ack(cmd: str) -> str:
    """`cmd` with its `# interlock-ok: ...` comment taken out (to the end of its line), as the refused command
    read before the acknowledgement was added."""
    return re.sub(r"#\s*interlock-ok:[^\n]*", "", cmd).strip()


def main() -> int:
    import time
    deadline = time.monotonic() + _DECISION_LIMIT
    raw = _read_raw()
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("not an object")
    except Exception as e:  # noqa: BLE001 - unreadable: closed when the text names an irreversible action
        payload, unreadable = None, e
    if payload is not None:
        if payload.get("tool_name") not in ("Bash", "PowerShell"):
            return 0
        ti = payload.get("tool_input") or {}
        cmd = str(ti.get("command") or "") if isinstance(ti, dict) else str(ti)
    else:
        cmd = raw
    if not cmd.strip():
        return 0
    try:
        lvl = B.level("interlock") if B else "keep"
    except Exception:  # noqa: BLE001 - an unreadable switch keeps the check on
        lvl = "keep"
    if "# interlock-ok:" in cmd:
        # The acknowledged re-issue: logged with its command's fingerprint (the comment left out), so the health
        # check can leave out the refusal of that same command it answers (#902).
        try:
            if B and payload is not None and lvl != "off":
                shell = "powershell" if payload.get("tool_name") == "PowerShell" else "bash"
                bare = without_ack(cmd)
                acked = decide(cmd, shell, "", deadline, lossless=False)[0]
                if acked:
                    B.record("interlock", acked[0][0], payload.get("session_id"), "shell", outcome="acknowledged",
                             command=bare, cwd=str(payload.get("cwd") or ""))
        except Exception:  # noqa: BLE001 - the acknowledgement lets the command through whatever the log does
            pass
        return 0
    if lvl == "off":
        return 0

    # A command whose only listed action is a branch delete, or a hard reset, that git shows loses nothing,
    # passes; the reading and that check share one deadline, and a decision not made by it is a refusal.
    if payload is None:
        shell = "bash"
        hits, passes = decide(raw, shell, "", deadline, lossless=False, raw=True)
    else:
        shell = "powershell" if payload.get("tool_name") == "PowerShell" else "bash"
        hits, passes = decide(cmd, shell, str(payload.get("cwd") or ""), deadline)
    if passes:
        return 0
    if not hits:
        return 0

    L = ["", "=" * 72,
         "  IRREVERSIBLE ACTION BLOCKED -- enumerate before destroying", "=" * 72, ""]
    for label, frag, destroys in hits:
        L.append(f"  {label}: `{frag}`")
        L.append(f"      destroys: {destroys}")
    L.append("")
    if any(h[0] == "branch delete" for h in hits):
        L += ["  A branch git shows is merged goes through without this block: every commit on a",
              "  remote-tracking branch, or an equivalent patch on the remote's default branch",
              "  (fetch first). This one has commits git can't find elsewhere, or a folder or name the",
              "  guard could not read. A pull request of your own that merged: session-dispatch's",
              "  `merge <n>` or `done` deletes its branch after checking it merged.", ""]
    if any(h[0] == "hard reset" for h in hits):
        L += ["  A hard reset git shows loses nothing goes through without this block: no uncommitted",
              "  change to a tracked file, nothing outside git where the target puts a file, and every",
              "  commit of HEAD still on the target, another branch or a remote-tracking branch. Nothing",
              "  may come before it but `cd <absolute or ./ folder> &&` (fetch first, as a command of its",
              "  own). This one would lose work, or has a folder, target or step the guard could not read.",
              ""]

    q = keywords(cmd, hits)
    try:
        mem = search_memory(q)
    except Exception:
        # A lesson that cannot be read must never turn a block into a crash.
        mem = []
    if mem:
        L.append("  WHAT WE ALREADY LEARNED ABOUT THIS:")
        for _, name, desc in mem:
            L.append(f"    [{name}]")
            L.append(f"      {desc}")
        L.append("")

    # THERE IS NO RAW-TRANSCRIPT SEARCH HERE, and the reason is worth keeping.
    #
    # A keyword search over a transcript corpus surfaces unrelated machine text
    # that merely shares the command's words, and filters (prose-only classification, a
    # literal-token requirement, over-fetch-and-narrow) do not reliably fix it.
    #
    # That is not a tuning failure, it is the corpus. Much of it is not prose,
    # BM25 ranks on overlap, and a destructive command's vocabulary ("delete",
    # "create", "drop") is common. Precision that low is actively harmful HERE
    # even though the same search is useful elsewhere: irrelevant evidence under
    # a safety block makes the block read as boilerplate, and boilerplate gets
    # dismissed. The interlock's whole value is that it is never ignored.
    #
    # So this reads CONCLUSIONS, not raw material. Curated memory is the layer
    # where an incident has already been judged worth keeping, so a match is
    # on point -- a lesson about a command for that command, a runbook for
    # deleting that kind of resource. Promoting raw incidents into
    # that layer is the consolidation pipeline's job, not the interlock's.
    if not mem:
        L.append("  No prior lesson matched this command. That is not clearance --")
        L.append("  it means nothing has been written down yet, so enumerate with")
        L.append("  more care, not less.")
        L.append("")

    L += [
        "  REQUIRED BEFORE RE-ISSUING:",
        "    1. List the target's ACTUAL CONTENTS with a command that enumerates",
        "       what IS there, not what is AVAILABLE. `zpool import` says 'no pools",
        "       available' about a pool that is already imported and online.",
        "    2. State the size and what it is.",
        "    3. For anything holding data the user has not written off, get an",
        "       explicit go-ahead first.",
        "",
        "  Do NOT reach for -f/--force to get past a safety refusal. That refusal",
        "  is usually correct -- it may be the only thing between you and a wipe.",
        "",
        "  Then re-issue WITH `# interlock-ok: <what you enumerated>` on the command.",
        "  The guard keeps no record of your listing, so the same command re-issued",
        "  without that comment is blocked again.",
        "=" * 72, "",
    ]
    try:
        if B:
            L.insert(-2, "  " + B.footer("interlock"))
    except Exception:  # noqa: BLE001 - a footer that cannot be built never turns a block into a crash
        pass
    if lvl == "warn":
        print(B.warn_json("\n".join(L).replace("IRREVERSIBLE ACTION BLOCKED", "IRREVERSIBLE ACTION (warning, not blocked)")))
        return 0
    try:  # the decision is made: recording it can fail, the block cannot
        if B:
            B.record("interlock", hits[0][0], (payload or {}).get("session_id"), "shell", payload=payload,
                     command=cmd if payload is not None else None,
                     unreadable=unreadable if payload is None else None,
                     cwd=str((payload or {}).get("cwd") or ""))
    except Exception:  # noqa: BLE001
        pass
    print("\n".join(L), file=sys.stderr)
    return 2


def _decide_child(shell: str, seconds: str) -> int:
    """decide()'s child: the command, folder and options as JSON on stdin, (labels, passes) as JSON on stdout,
    decided within `seconds` of its start."""
    import time
    deadline = time.monotonic() + float(seconds)
    job = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    hits, passes = _decide_here(str(job["cmd"]), shell, str(job.get("cwd") or ""), deadline,
                                bool(job.get("lossless")), bool(job.get("raw")))
    sys.stdout.write(json.dumps({"hits": [list(h) for h in hits], "passes": passes}))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--decide"] and len(sys.argv) == 4 and sys.argv[2] in ("bash", "powershell"):
        sys.exit(_decide_child(sys.argv[2], sys.argv[3]))
    sys.exit(main())
