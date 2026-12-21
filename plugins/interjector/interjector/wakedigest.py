"""The poll's wake digest: a local agent sorts a wake's findings by urgency and adds a one-line headline.

Off by default. On when `dispatch.wake_digest_command` names a local agent command (docs/LOCAL-AGENTS.md):
the poll then hands every wake of at least `dispatch.wake_digest_min` findings to that command, with no
Claude call in the path. What the session reads changes in two ways only:

- the finding lines come in the order the agent gave, when that order is a true permutation of them
  (every finding exactly once); any other answer leaves the poll's own order, so nothing is ever dropped,
  merged or rewritten;
- one line after the WAKE line: `local digest (UNVERIFIED, <model> on <machine>): <headline>`.

A command that is missing, slow, failing or answering nonsense costs one short note line and the wake
goes out as it would have without it. The command gets the findings on standard input, numbered, and
never through a shell; its arguments are fixed text.

THE CONTRACT the command keeps (any program can; the reference is a local-model wrapper that speaks it):

    <command> --json --job sort --format json --task "<TASK>"   < "1. first finding\n2. second ..."

    stdout  {"ok": true, "answer": "<JSON text>", "model": "...", "machine": "..."}   exit 0
            {"ok": false, "error": "..."}                                             exit non-zero

where the answer parses as {"order": [finding numbers], "headline": "..."}.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))

# The task goes on a command line, and on Windows a .cmd wrapper hands it through cmd.exe, which re-reads
# quotes and & | < > ^ % !. So it holds none of those (test_wake_digest checks it), and no braces either.
TASK = ("Sort these {n} numbered orchestrator findings by urgency, most urgent first: something the owner "
        "asked for or must decide, then failures and errors, then stuck or waiting work, then housekeeping "
        "(leftover branches, worktrees, sessions to archive). Reply with one JSON object only, with two keys: "
        "order, a list of all {n} finding numbers from 1 to {n}, each exactly once; and headline, one line "
        "under 120 characters naming what needs action first.")
CMD_UNSAFE = set('"&|<>^%!')
TIMEOUT_S = 120.0
HEADLINE_MAX = 160


def task(n: int) -> str:
    """The fixed task text for a wake of n findings (the count is the only thing that varies)."""
    return TASK.format(n=int(n))


def _clean(text, cap: int = HEADLINE_MAX) -> str:
    """One printable line: control characters dropped, whitespace collapsed, capped. What a model or a command
    says can never add a line to the wake or move the terminal."""
    s = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    return " ".join(s.split())[:cap]


AUTO = "auto"
AUTO_PROGRAM = "ask-local"     # the local agent command docs/LOCAL-AGENTS.md describes, when it is installed


def command(setting) -> list[str]:
    """The argv prefix from the setting: a list as given, or one program (no splitting, no shell). [] = off.
    "auto" (the default) is AUTO_PROGRAM when it is on PATH, else off, silently; "off" is off."""
    if isinstance(setting, list):
        return [str(x) for x in setting if str(x).strip()]
    s = str(setting or "").strip()
    if s.lower() == "off":
        return []
    if s.lower() == AUTO:
        return [AUTO_PROGRAM] if shutil.which(AUTO_PROGRAM) else []
    if s.startswith("["):
        try:
            v = json.loads(s)
            return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []
        except ValueError:
            return []
    return [s] if s else []


def _resolve(argv: list[str]) -> list[str] | None:
    """A bare name is looked up on PATH only (never in the poll's current folder); a path is used as given."""
    exe = argv[0]
    if os.sep in exe or (os.altsep and os.altsep in exe):
        found = exe if os.path.isfile(exe) else None
    else:
        found = shutil.which(exe)
    return [found] + argv[1:] if found else None


def numbered(found: list[str]) -> str:
    return "\n".join(f"{i}. {line}" for i, line in enumerate(found, 1))


def parse(stdout: str, n: int) -> tuple[list[int] | None, str, str]:
    """(order as 0-based indexes or None, headline, who answered) from the command's JSON. Raises ValueError
    with a short reason when the reply is not usable at all."""
    d = json.loads(stdout or "")
    if not isinstance(d, dict):
        raise ValueError("not a JSON object")
    if not d.get("ok"):
        raise ValueError(_clean(d.get("error") or "the command said no"))
    who = f"{_clean(d.get('model') or 'a local model', 60)} on {_clean(d.get('machine') or 'a local machine', 60)}"
    ans = d.get("answer")
    a = json.loads(ans) if isinstance(ans, str) else ans
    if not isinstance(a, dict):
        raise ValueError("the answer is not a JSON object")
    head = _clean(a.get("headline"))
    order = a.get("order")
    ok = (isinstance(order, list) and len(order) == n
          and all(isinstance(x, int) and not isinstance(x, bool) for x in order)
          and sorted(order) == list(range(1, n + 1)))
    return ([x - 1 for x in order] if ok else None), head, who


def run_tree(argv: list[str], data: bytes, timeout: float) -> subprocess.CompletedProcess:
    """Run argv with `data` on standard input. On timeout the whole process tree is killed before
    TimeoutExpired is raised: a wrapper (a .cmd on Windows) whose child holds the pipes would otherwise keep
    the poll waiting long past the timeout."""
    kw: dict = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(argv, **kw)
    try:
        out, err = p.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                import signal
                os.killpg(p.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            p.kill()
            p.communicate(timeout=5)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        raise
    return subprocess.CompletedProcess(argv, p.returncode, out, err)


SUMMARY_TASK = ("Summarise these {n} numbered status reports from coding sessions to their orchestrator in one line "
                "under 120 characters, naming anything blocked or failed first. Reply with one JSON object only, "
                "with one key: headline.")


def game_hold() -> str | None:
    """The plain line when game mode is on and a local agent must not run (it may load a model on the GPU, and its
    GPU use cannot be limited from here, so both `game.local_models` modes hold it), else None. Never raises."""
    try:
        import gk_localgate as LG
        return LG.skipped(what="the local digest agent")
    except Exception:  # noqa: BLE001 - no reading: the agent runs as before
        return None


def headline(texts: list[str], argv_prefix: list[str], timeout: float = TIMEOUT_S, run=run_tree) -> str:
    """One UNVERIFIED line summarising the digest's reports, from the local agent (`--job summarise`), or '' when
    there is no agent or it fails. The reports themselves are never changed or dropped; this is only a head line."""
    try:
        if game_hold():
            return ""
        argv = _resolve(argv_prefix) if argv_prefix and texts else None
        if not argv:
            return ""
        r = run(argv + ["--json", "--job", "summarise", "--format", "json", "--task",
                        SUMMARY_TASK.format(n=len(texts))],
                numbered([" ".join(str(t).split())[:400] for t in texts]).encode("utf-8"), timeout)
        stdout = r.stdout.decode("utf-8", "replace") if isinstance(r.stdout, bytes) else str(r.stdout or "")
        d = json.loads(stdout or "")
        if not isinstance(d, dict) or not d.get("ok"):
            return ""
        ans = d.get("answer")
        a = json.loads(ans) if isinstance(ans, str) else ans
        head = _clean(a.get("headline")) if isinstance(a, dict) else ""
        who = _clean(d.get("model") or "a local model", 60)
        return f"local summary, UNVERIFIED, {who}: {head}" if head else ""
    except Exception:  # noqa: BLE001 - the summary is extra; the digest line goes out without it
        return ""


# The secretary's one task text (interjector/secretary.py), with the answer as this contract's JSON object.
from interjector import secretary as _SEC  # noqa: E402

JUDGE_TASK = _SEC.local_task()
NEEDS = "orchestrator"
ROUTINE = "routine"
DATA_BEGIN, DATA_END = "BEGIN FINDING DATA", "END FINDING DATA"


FRAME_MAX = 600        # the most characters of one finding the judge sees (framed)


def framed(line: str) -> str:
    """The finding as the judge sees it: one cleaned, capped line between fixed data markers, with any copy of the
    markers taken out of the text itself, so text from outside (a title) cannot close the frame early."""
    text = _clean(line, FRAME_MAX)
    import re
    text = re.sub(r"(?i)\b(?:begin|end)\s+finding\s+data\b", " ", text)
    return f"{DATA_BEGIN}\n{' '.join(text.split())}\n{DATA_END}\n"


def judge(line: str, argv_prefix: list[str], timeout: float = TIMEOUT_S, run=run_tree) -> tuple:
    """(verdict, why) for one finding whose class no rule settles: ('routine', why) only when the local agent
    answered exactly that; anything else (no agent, game mode holding it, an error, a timeout, an answer that does
    not parse or says something else) is ('orchestrator', why): fail towards telling. `why` is the agent's own text,
    cleaned to one capped line: UNTRUSTED, only ever quoted as data. The command and its arguments are fixed; the
    answer can never change what runs."""
    try:
        if game_hold():
            return NEEDS, "the local agent is held while game mode is on"
        argv = _resolve(argv_prefix) if argv_prefix else None
        if not argv:
            return NEEDS, "no local agent is set"
        r = run(argv + ["--json", "--job", "classify", "--format", "json", "--task", JUDGE_TASK],
                framed(line).encode("utf-8"), timeout)
        if getattr(r, "returncode", 1) != 0:
            return NEEDS, "the local agent failed"
        stdout = r.stdout.decode("utf-8", "replace") if isinstance(r.stdout, bytes) else str(r.stdout or "")
        d = json.loads(stdout or "")
        if not isinstance(d, dict) or not d.get("ok"):
            return NEEDS, "the local agent did not answer"
        ans = d.get("answer")
        a = json.loads(ans) if isinstance(ans, str) else ans
        if not isinstance(a, dict):
            return NEEDS, "the local agent's answer did not parse"
        verdict = str(a.get("verdict") or "").strip().lower()
        why = _clean(a.get("why"), 160)
        if verdict == ROUTINE:
            return ROUTINE, why
        return NEEDS, why or "the local agent said it needs the orchestrator"
    except Exception:  # noqa: BLE001 - a timeout, a missing program, nonsense: the orchestrator is told
        return NEEDS, "the local agent did not answer in time or could not be run"


def digest(found: list[str], argv_prefix: list[str], timeout: float = TIMEOUT_S, run=run_tree) -> dict:
    """{lines: the findings in the order to print, note: the line to add after the WAKE line or '',
    reordered: bool, ok: bool}. Never raises: a failed digest is a note, and the findings are untouched."""
    out = {"lines": list(found), "note": "", "reordered": False, "ok": False}
    try:
        held = game_hold()
        if held:
            out["note"] = "local digest skipped: " + _clean(held, 200)
            return out
        argv = _resolve(argv_prefix) if argv_prefix else None
        if not argv:
            out["note"] = "local digest skipped: " + _clean(argv_prefix[0] if argv_prefix else "no command", 80) \
                + " not found"
            return out
        try:
            r = run(argv + ["--json", "--job", "sort", "--format", "json", "--task", task(len(found))],
                    numbered(found).encode("utf-8"), timeout)
        except subprocess.TimeoutExpired:
            out["note"] = f"local digest skipped: no answer in {int(timeout)} s"
            return out
        except OSError as e:
            out["note"] = f"local digest skipped: the command did not start ({type(e).__name__})"
            return out
        stdout = r.stdout.decode("utf-8", "replace") if isinstance(r.stdout, bytes) else str(r.stdout or "")
        try:
            order, head, who = parse(stdout, len(found))
        except (ValueError, TypeError, AttributeError) as e:
            out["note"] = "local digest skipped: " + (_clean(e) or "unusable reply")
            return out
    except Exception as e:  # noqa: BLE001 - the digest is extra; the wake goes out without it
        out["note"] = f"local digest skipped: it failed ({type(e).__name__})"
        return out
    out["ok"] = True
    if order is not None:
        out["lines"] = [found[i] for i in order]
        out["reordered"] = True
    tail = "" if order is not None else " (its order did not list every finding once, so the poll's own order stands)"
    out["note"] = f"local digest (UNVERIFIED, {who}): {head or 'no headline'}{tail}"
    return out
