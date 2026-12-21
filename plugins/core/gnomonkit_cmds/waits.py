"""gnomonkit wait-ci / pr-status / wait-job: wait once, answer once, instead of sleeping and checking again.

    gnomonkit wait-ci [PR] [--repo OWNER/NAME] [--run ID] [--interval S] [--timeout M] [--json]
        wait, with no model turn, until every check on the pull request's CURRENT head (or one workflow run) is
        final, then print one short answer: green, or each failed check with the failing test names read from
        its log; and whether GitHub says the pull request can merge, and why not. Run it in the background: the
        session is woken once, when it exits.
    gnomonkit pr-status [PR] [--repo OWNER/NAME] [--json]
        the same answer now, without waiting, plus the review state and the pull requests stacked on it.
    gnomonkit wait-job [ID] [--log FILE] [--timeout M] [--json]
        wait for a heavy-job queue job to finish, then print its exit code and the last useful lines of its
        output, once. With no ID: this session's newest job.

Why: a session that sleeps and reads the checks again spends a model turn, at full context, on every look.
These commands do the waiting in a plain process and the model reads one answer.

GitHub calls go through the shared pace every Gnomonkit command uses (hooks/gk_ghpace.py, through
_work_source.gh), never around it: one `gh pr view` per look (the checks of the head come with it), at most
one look a minute (`--interval`, default 120 s; the first look is at once). A look GitHub refuses for its rate
limit doubles the interval (up to 15 minutes) and says so on stderr; the wait gives up at `--timeout` (default
90 minutes) and says so plainly, with what it saw last. Logs are read only for the checks that failed, once
each, when the wait ends. A push during the wait starts the wait over for the new head.

These commands only read. They never re-run, start or cancel a workflow (the CI-runner guard forbids it) and
never merge: merging stays with `dispatch.py merge`.

Green means: every check on the head is final, none failed, at least one really ran (skipped and neutral do not
count), GitHub has worked out the merge state (not UNKNOWN), it does not block the merge with every check passed
and no review asked for (a required check that has not reported), and a second look agrees (same head, same
checks), so one fast check on a just-pushed head is never green alone.

Each check counts by its newest run on the head alone: a run that a newer run of the same check replaced (a
re-run, or a new run after a title edit) is ignored, and so is a cancelled check from an older run of a workflow
that ran again. A check whose newest run was cancelled is answered "cancelled", not failed. No log is read for a
job that never started: it has none.

Exit codes: 0 green (wait-job: the job's exit was 0); 1 a check failed or was cancelled, or the pull request
conflicts with its base branch (wait-job: the job failed, or left the queue without running); 2 not final: gave
up at the time limit, still pending (pr-status), no checks, or checks passed but the merge state is not settled;
3 GitHub or the queue could not be read, or no such job; 4 nothing ran (every check skipped or neutral).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

from . import _common as C
from . import _work_source as W

DEFAULT_INTERVAL_S = 120.0
LEAST_INTERVAL_S = 60.0          # never more than one look a minute, whatever --interval says
MOST_INTERVAL_S = 900.0          # a rate-limited wait backs off to this at most
DEFAULT_TIMEOUT_MIN = 90.0
NO_CHECKS_GRACE_S = 600.0        # a head with no checks at all after this long is answered "no checks"
BLOCKED_SETTLE_S = 600.0         # passed checks GitHub still blocks (no review asked) are answered after this long
CONFIRM_S = LEAST_INTERVAL_S     # a green first seen is looked at once more, this much later, before it is answered
TRANSIENT_TRIES = 3              # a look that fails for a passing reason (offline, a bad answer) ends the wait on
                                 # the third failure in a row; auth, missing gh and not-found end it at once
JOB_POLL_S = 10.0                # wait-job reads a local file, no GitHub call
DEFAULT_JOB_TIMEOUT_MIN = 180.0
MAX_TESTS = 10                   # failing test names shown per check
MAX_LOG_LINES = 12               # useful lines shown for a failed job

PR_FIELDS = ("number,url,state,isDraft,headRefOid,headRefName,baseRefName,mergeable,mergeStateStatus,"
             "reviewDecision,statusCheckRollup")

EXIT_GREEN, EXIT_FAILED, EXIT_GAVE_UP, EXIT_ERROR, EXIT_NOTHING_RAN = 0, 1, 2, 3, 4

_PENDING_STATES = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"}
_GOOD = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_NOT_RUN = {"NEUTRAL", "SKIPPED"}            # final and not failed, but nothing was checked
_REVIEW_WAIT = {"REVIEW_REQUIRED", "CHANGES_REQUESTED"}
_MERGE_WHY = {
    "BEHIND": "behind its base branch (update it)",
    "BLOCKED": "blocked by a required check or review",
    "DIRTY": "conflicts with its base branch",
    "DRAFT": "a draft",
    "UNSTABLE": "a non-required check failed",
    "HAS_HOOKS": "mergeable, with merge hooks",
    "UNKNOWN": "GitHub has not worked it out yet",
}


def register(sub) -> None:
    doc = __doc__.split("\n\n")[0]
    p = sub.add_parser("wait-ci", help="wait for a pull request's checks on its current head, then answer once",
                       description=doc)
    p.add_argument("pr", nargs="?", help="pull request number or URL (default: the current branch's)")
    p.add_argument("--repo", metavar="OWNER/NAME", help="the repository (default: the one in this folder)")
    p.add_argument("--run", metavar="ID", help="wait for one workflow run instead of a pull request")
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S,
                   help="seconds between looks (default %d, at least %d)" % (DEFAULT_INTERVAL_S, LEAST_INTERVAL_S))
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_MIN, metavar="MIN",
                   help="give up after this many minutes (default %d)" % DEFAULT_TIMEOUT_MIN)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_wait_ci)

    p = sub.add_parser("pr-status", help="a pull request's checks, mergeability, reviews and stacked PRs, now",
                       description=doc)
    p.add_argument("pr", nargs="?", help="pull request number or URL (default: the current branch's)")
    p.add_argument("--repo", metavar="OWNER/NAME", help="the repository (default: the one in this folder)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pr_status)

    p = sub.add_parser("wait-job", help="wait for a queue job to finish, then print its exit code and last lines",
                       description=doc)
    p.add_argument("id", nargs="?", help="the queue job id (default: this session's newest job)")
    p.add_argument("--log", metavar="FILE", help="read the last lines from this file (the job's own output file) "
                                                  "when the queue kept none")
    p.add_argument("--timeout", type=float, default=DEFAULT_JOB_TIMEOUT_MIN, metavar="MIN",
                   help="give up after this many minutes (default %d)" % DEFAULT_JOB_TIMEOUT_MIN)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_wait_job)


def _say(line: str) -> None:
    print("gnomonkit: " + line, file=sys.stderr, flush=True)


# ---- reading GitHub ------------------------------------------------------------------------------------------
def _repo_args(repo) -> list:
    return ["--repo", repo] if repo else []


def read_pr(pr, repo, gh=None) -> dict:
    """One look: the pull request with its head's checks (one `gh pr view`, through the pace, never cached:
    the answer decides what the session does next)."""
    gh = gh or W.gh_json
    args = ["pr", "view"] + ([str(pr)] if pr else []) + ["--json", PR_FIELDS] + _repo_args(repo)
    d = gh(args)
    if not isinstance(d, dict):
        raise W.GhError("gh pr view answered something that is not a pull request")
    return d


def read_run(run, repo, gh=None) -> dict:
    gh = gh or W.gh_json
    d = gh(["run", "view", str(run), "--json", "databaseId,name,status,conclusion,headSha,url,jobs"]
           + _repo_args(repo))
    if not isinstance(d, dict):
        raise W.GhError("gh run view answered something that is not a run")
    return d


def repo_of_url(url) -> str | None:
    m = re.match(r"https?://[^/]+/([^/]+/[^/]+)/(?:pull|actions)/", str(url or ""))
    return m.group(1) if m else None


def job_id_of(url) -> str | None:
    """The Actions job id in a check's details link (.../actions/runs/R/job/J), or None (another CI)."""
    m = re.search(r"/actions/runs/\d+/job(?:s)?/(\d+)", str(url or ""))
    return m.group(1) if m else None


def read_log(repo: str, job: str, gh=None) -> str:
    gh = gh or W.gh
    return gh(["api", "repos/%s/actions/jobs/%s/logs" % (repo, job)]) or ""


# ---- judging the checks --------------------------------------------------------------------------------------
def _state(status: str, concl: str) -> str:
    if status != "COMPLETED":
        return "pending"
    if concl in _GOOD or not concl:
        return "ok"
    return "cancelled" if concl == "CANCELLED" else "failed"


def _never_started(started) -> bool:
    """A job GitHub never started: its start time is given and empty or the zero time (no log exists for it)."""
    return not started or str(started).startswith("0001-")


def run_id_of(url) -> int:
    m = re.search(r"/actions/runs/(\d+)", str(url or ""))
    return int(m.group(1)) if m else 0


def newest_runs(rollup) -> list:
    """The rollup with, per check (workflow and name), only its newest run on the head: a check that ran again on
    the same commit (a re-run, or a new run after a title edit) counts by its last run alone. A cancelled check
    from an older run of a workflow that has a newer run on the head is dropped too: a run cancelled before its
    matrix expanded has job names (`${{ matrix.x }}`) that no newer run repeats."""
    def order(item):
        i, c = item
        url = c.get("detailsUrl") or c.get("targetUrl")
        return (int(job_id_of(url) or 0), str(c.get("startedAt") or c.get("createdAt") or ""), i)

    newest = {}
    for i, c in sorted(enumerate(c for c in rollup or [] if isinstance(c, dict)), key=order):
        key = (c.get("workflowName") or "", c.get("name") or c.get("context") or "")
        newest[key] = (i, c)
    kept = [c for _, c in sorted(newest.values(), key=lambda x: x[0])]
    last_run = {}
    for c in kept:
        r = run_id_of(c.get("detailsUrl"))
        if c.get("workflowName") and r:
            last_run[c["workflowName"]] = max(last_run.get(c["workflowName"], 0), r)
    return [c for c in kept
            if not (str(c.get("conclusion") or "").upper() == "CANCELLED" and c.get("workflowName")
                    and 0 < run_id_of(c.get("detailsUrl")) < last_run.get(c["workflowName"], 0))]


def checks_of(rollup) -> list:
    """[{name, state: pending|ok|failed|cancelled, conclusion, url}] for a statusCheckRollup (check runs and
    statuses), counting each check by its newest run on the head only (newest_runs)."""
    out = []
    for c in newest_runs(rollup):
        if not isinstance(c, dict):
            continue
        if c.get("__typename") == "StatusContext" or ("context" in c and "status" not in c):
            name, st = c.get("context") or "status", str(c.get("state") or "").upper()
            url = c.get("targetUrl")
            state = "pending" if st in _PENDING_STATES or not st else "ok" if st in _GOOD else "failed"
            concl = st
        else:
            name, status = c.get("name") or c.get("workflowName") or "check", str(c.get("status") or "").upper()
            concl = str(c.get("conclusion") or "").upper()
            url = c.get("detailsUrl")
            state = _state(status, concl)
        row = {"name": name, "state": state, "conclusion": concl.lower(), "url": url,
               "skipped": state == "ok" and concl in _NOT_RUN}
        if "startedAt" in c and _never_started(c.get("startedAt")):
            row["never_started"] = True
        out.append(row)
    return out


def run_checks(run: dict) -> list:
    out = []
    for j in run.get("jobs") or []:
        status, concl = str(j.get("status") or "").upper(), str(j.get("conclusion") or "").upper()
        state = _state(status, concl)
        row = {"name": j.get("name") or "job", "state": state, "conclusion": concl.lower(),
               "url": j.get("url"), "job": str(j.get("databaseId") or "") or None,
               "skipped": state == "ok" and concl in _NOT_RUN}
        if "startedAt" in j and _never_started(j.get("startedAt")):
            row["never_started"] = True
        out.append(row)
    return out


def final(checks: list) -> bool:
    return bool(checks) and all(c["state"] != "pending" for c in checks)


def ran(checks: list) -> list:
    """The checks that passed by running (not skipped or neutral)."""
    return [c for c in checks if c["state"] == "ok" and not c.get("skipped")]


# ---- failing test names from a log ---------------------------------------------------------------------------
_STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_TEST_PATTERNS = [
    re.compile(r"^(?:FAILED|ERROR) (\S+::\S+)"),                         # pytest short summary
    re.compile(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)"),                  # unittest
    re.compile(r"^\s*--- FAIL: (\S+)"),                                  # go test
    re.compile(r"^\s*(?:\u2715|\u00d7|\u2716)\s+(.+?)(?:\s+\(\d+\s*m?s\))?$"),  # jest / vitest
    re.compile(r"^\s*FAIL\s+(\S+\.(?:[jt]sx?|mjs|cjs))\b"),              # jest / vitest file
]
# mocha-style numbered failures ("  1) suite name"): only after the runner's own "N failing" line, so a numbered
# list elsewhere in a log is never taken for test names.
_NUMBERED = re.compile(r"^\s*\d+\) (.+)$")
_FAILING_MARK = re.compile(r"^\s*\d+ failing\b")
# A step's error line. GitHub masks secret values in logs, and a masked value can turn the `##` into `***`.
_ERROR_LINE = re.compile(r"^(?:##|\*\*\*)\[error\](.+)")
_BARE_EXIT = re.compile(r"^Process completed with exit code \d+\.?$")
_LOG_NOISE = re.compile(r"^(?:##|\*\*\*)\[(?:group|endgroup|command|debug|warning|notice)\]|^\s*$")


def failing_tests(log: str, limit: int = MAX_TESTS) -> tuple:
    """(test names, error lines) found in a CI job log: the names of failed tests by the common runners' own
    summary lines, and when none, the step's `##[error]` lines. An error line that only gives the exit code
    comes with the three output lines before it, which usually say why. Never the log itself."""
    tests, errors, before, numbered = [], [], [], False
    for raw in (log or "").splitlines():
        ln = _ANSI.sub("", _STAMP.sub("", raw)).rstrip()
        m = _ERROR_LINE.match(ln)
        if m:
            e = m.group(1).strip()
            if _BARE_EXIT.match(e):
                e = " / ".join(before[-3:] + [e]) if before else e
            if e and e not in errors:
                errors.append(e[:400])
            continue
        if not _LOG_NOISE.match(ln):
            before = (before + [ln.strip()[:100]])[-3:]
        if _FAILING_MARK.match(ln):
            numbered = True
            continue
        if numbered:
            m = _NUMBERED.match(ln)
            if m:
                if m.group(1).strip() not in tests:
                    tests.append(m.group(1).strip()[:200])
                continue
        for pat in _TEST_PATTERNS:
            m = pat.match(ln)
            if m:
                name = "%s.%s" % (m.group(2), m.group(1)) if pat is _TEST_PATTERNS[1] else m.group(1).strip()
                if name and name not in tests:
                    tests.append(name[:200])
                break
    return tests[:limit], errors[:3]


def add_failures(checks: list, repo: str | None, gh=None, say=_say) -> None:
    """Fill each failed check's `tests` and `errors` from its job log: one log read per failed check, only for
    GitHub Actions checks; a log that cannot be read is said, not fatal."""
    for c in checks:
        if c["state"] != "failed" or c.get("never_started"):    # a job that never started has no log
            continue
        job = c.get("job") or job_id_of(c.get("url"))
        if not job or not repo:
            continue
        try:
            log = read_log(repo, job, gh)
        except W.GhError as e:
            c["log_error"] = str(e)[:200]
            continue
        if not log.strip():
            c["log_error"] = "the log is empty or has expired"
            continue
        c["tests"], c["errors"] = failing_tests(log)


# ---- the answer ----------------------------------------------------------------------------------------------
def merge_words(pr: dict) -> str:
    if str(pr.get("state") or "").upper() == "MERGED":
        return "already merged"
    if str(pr.get("state") or "").upper() == "CLOSED":
        return "closed"
    m, s = str(pr.get("mergeable") or "").upper(), str(pr.get("mergeStateStatus") or "").upper()
    if pr.get("isDraft"):
        return "not mergeable: a draft"
    if s == "CLEAN":
        return "mergeable"
    if m == "CONFLICTING":
        return "not mergeable: conflicts with its base branch"
    why = _MERGE_WHY.get(s)
    if s == "HAS_HOOKS":
        return why
    if m == "MERGEABLE" and s in ("", "UNSTABLE"):
        return "mergeable" + (" (%s)" % why if why else "")
    return "not mergeable: %s" % (why or (s.lower() or m.lower() or "unknown"))


def conflicts(pr: dict) -> bool:
    """An open pull request GitHub says conflicts with its base branch (mergeable CONFLICTING or state DIRTY)."""
    if str(pr.get("state") or "").upper() in ("MERGED", "CLOSED"):
        return False
    return (str(pr.get("mergeable") or "").upper() == "CONFLICTING"
            or str(pr.get("mergeStateStatus") or "").upper() == "DIRTY")


def verdict(checks: list, pr: dict | None = None) -> str:
    """green only when every check is final, none failed, at least one really ran (a rollup of skipped or neutral
    checks is "nothing ran": a draft whose workflows skip drafts is not green), and, for a pull request, GitHub
    has settled its merge state: "not final" while it reads UNKNOWN, "blocked" while it blocks the merge with all
    checks passed and no review asked for (a required check that has not reported yet). A merged or closed pull
    request needs no merge state. A pull request that conflicts with its base branch is "conflict" whatever its
    checks say: it cannot merge, and its checks may never run."""
    if pr is not None and conflicts(pr):
        return "conflict"
    if not checks:
        return "no checks"
    if not final(checks):
        return "pending"
    if any(c["state"] == "failed" for c in checks):
        return "failed"
    if any(c["state"] == "cancelled" for c in checks):
        return "cancelled"
    if not ran(checks):
        return "nothing ran"
    if pr is None or str(pr.get("state") or "").upper() in ("MERGED", "CLOSED"):
        return "green"
    s, m = str(pr.get("mergeStateStatus") or "").upper(), str(pr.get("mergeable") or "").upper()
    if s == "UNKNOWN" or m == "UNKNOWN":
        return "not final"
    if s == "BLOCKED" and str(pr.get("reviewDecision") or "").upper() not in _REVIEW_WAIT:
        return "blocked"
    return "green"


def answer(pr: dict | None, checks: list, extra: dict | None = None) -> dict:
    a = {"verdict": verdict(checks, pr), "checks": checks}
    if pr is not None:
        a.update({"pr": pr.get("number"), "url": pr.get("url"), "head": str(pr.get("headRefOid") or "")[:12],
                  "merge": merge_words(pr), "behind": str(pr.get("mergeStateStatus") or "").upper() == "BEHIND",
                  "review_wait": str(pr.get("mergeStateStatus") or "").upper() == "BLOCKED"
                  and str(pr.get("reviewDecision") or "").upper() in _REVIEW_WAIT})
    a.update(extra or {})
    return a


def text(a: dict) -> str:
    what = ("PR #%s" % a["pr"]) if a.get("pr") else ("run %s" % a.get("run")) if a.get("run") else "checks"
    head = (" at %s" % a["head"]) if a.get("head") else ""
    failed = [c for c in a["checks"] if c["state"] == "failed"]
    pending = [c for c in a["checks"] if c["state"] == "pending"]
    cancelled = [c for c in a["checks"] if c["state"] == "cancelled"]
    if a.get("gave_up"):
        first = "%s%s: gave up after %s; %s" % (what, head, a["gave_up"],
                                               "%d check(s) still pending (%s)" % (len(pending), ", ".join(
                                                   c["name"] for c in pending[:5])) if pending else a["verdict"])
    elif a["verdict"] == "green":
        skipped = len(a["checks"]) - len(ran(a["checks"]))
        first = "%s%s: green (%d check(s) passed%s)%s" % (
            what, head, len(ran(a["checks"])), ", %d skipped" % skipped if skipped else "",
            "; waiting for a review before it can merge" if a.get("review_wait") else "")
    elif a["verdict"] == "conflict":
        done = len(a["checks"]) - len(pending)
        first = "%s%s: CONFLICTS with its base branch: rebase or merge the base first%s" % (
            what, head, " (checks: %d of %d final)" % (done, len(a["checks"])) if a["checks"] else
            " (no checks run on it)")
    elif a["verdict"] == "nothing ran":
        first = "%s%s: NOTHING RAN: all %d check(s) skipped or neutral (a draft, or a path filter?)" % (
            what, head, len(a["checks"]))
    elif a["verdict"] == "not final":
        first = "%s%s: checks passed, but GitHub has not worked out the merge state yet: not final" % (what, head)
    elif a["verdict"] == "blocked":
        first = ("%s%s: checks passed, but GitHub blocks the merge with no review asked for: a required check "
                 "may not have reported; not final" % (what, head))
    elif a["verdict"] == "failed":
        first = "%s%s: FAILED: %s%s" % (what, head, ", ".join(c["name"] for c in failed),
                                        "; cancelled: " + ", ".join(c["name"] for c in cancelled) if cancelled else "")
    elif a["verdict"] == "cancelled":
        first = "%s%s: CANCELLED: %s (the newest run of each was cancelled, none failed; run it again)" % (
            what, head, ", ".join(c["name"] for c in cancelled))
    elif a["verdict"] == "pending":
        first = "%s%s: %d of %d check(s) still running (%s)" % (what, head, len(pending), len(a["checks"]),
                                                                ", ".join(c["name"] for c in pending[:5]))
    else:
        first = "%s%s: no checks reported for this head" % (what, head)
    lines = [first]
    for c in failed:
        if c.get("never_started"):
            lines.append("  %s: %s before it started, so it has no log" % (c["name"], c.get("conclusion") or "failed"))
        elif c.get("tests"):
            lines.append("  %s: %s" % (c["name"], ", ".join(c["tests"])))
        elif c.get("errors"):
            lines.append("  %s: %s" % (c["name"], " | ".join(c["errors"])))
        elif c.get("log_error"):
            lines.append("  %s: log not read (%s)" % (c["name"], c["log_error"]))
        elif "tests" in c:
            lines.append("  %s: %s, no failing test names or error lines found in its log (%s)"
                         % (c["name"], c.get("conclusion") or "failed", c.get("url") or "no link"))
        elif c.get("url"):
            lines.append("  %s: %s (%s)" % (c["name"], c.get("conclusion") or "failed", c["url"]))
    if a.get("merge"):
        lines.append("merge: " + a["merge"])
    if a.get("review"):
        lines.append("review: " + a["review"])
    if a.get("stacked") is not None:
        lines.append("stacked on it: " + (", ".join("#%s" % n for n in a["stacked"]) or "none"))
    if a.get("stale"):
        lines.append("note: GitHub refused the last looks for its rate limit; this is the last look that GitHub "
                     "answered")
    if a.get("restarted"):
        lines.append("note: the head moved during the wait (%s); this answer is for the new head" % a["restarted"])
    return "\n".join(lines)


def exit_code(a: dict) -> int:
    if a.get("gave_up"):
        return EXIT_GAVE_UP
    return {"green": EXIT_GREEN, "failed": EXIT_FAILED, "conflict": EXIT_FAILED, "cancelled": EXIT_FAILED,
            "nothing ran": EXIT_NOTHING_RAN}.get(a["verdict"], EXIT_GAVE_UP)


def _emit(a: dict, as_json: bool) -> int:
    print(json.dumps(a, indent=1) if as_json else text(a))
    return exit_code(a)


# ---- the wait ------------------------------------------------------------------------------------------------
_FATAL_KINDS = {"auth", "missing", "not-found"}


def _look(read, gap: float, interval: float, fails: list, say=_say) -> tuple:
    """(answer or None, the gap before the next look) for one look. A rate-limited look doubles the gap (up to
    MOST_INTERVAL_S); a look that fails for a passing reason (offline, a timeout, an answer that is not JSON)
    is said and tried again after the gap, up to TRANSIENT_TRIES in a row; auth, a missing gh and not-found
    end the wait at once (raised), and so does the last passing failure. A good look resets both."""
    try:
        d = read()
    except W.GhError as e:
        if limited(e):
            gap = min(MOST_INTERVAL_S, gap * 2)
            say("GitHub refused a look for its rate limit; next look in %d s, not before" % gap)
            return None, gap
        fails[0] += 1
        if getattr(e, "kind", "") in _FATAL_KINDS or fails[0] >= TRANSIENT_TRIES:
            raise
        say("a look failed (%s); trying again in %d s (%d of %d)" % (str(e)[:120], gap, fails[0],
                                                                    TRANSIENT_TRIES))
        return None, gap
    fails[0] = 0
    return d, interval


def wait_pr(pr, repo, interval: float = DEFAULT_INTERVAL_S, timeout_s: float = DEFAULT_TIMEOUT_MIN * 60,
            gh=None, gh_text=None, clock=time.time, sleep=time.sleep, say=_say) -> dict:
    """Look at the pull request until every check on its current head is final (or the time limit), then fill
    in the failures. A rate-limited look doubles the interval; anything else GitHub refuses ends the wait."""
    interval = max(LEAST_INTERVAL_S, float(interval or DEFAULT_INTERVAL_S))
    start, gap, head, since, restarted, d = clock(), interval, None, clock(), None, None
    fails, seen_green, last = [0], None, None   # seen_green: (head, check names) of a green to confirm
    while True:
        d, gap = _look(lambda: read_pr(pr, repo, gh), gap, interval, fails, say)
        if d is not None:
            h = d.get("headRefOid")
            if head is not None and h != head:
                restarted, since, seen_green = "%s -> %s" % (str(head)[:12], str(h)[:12]), clock(), None
                say("the head moved to %s; waiting for its checks" % str(h)[:12])
            head = h
            checks = checks_of(d.get("statusCheckRollup"))
            v, age = verdict(checks, d), clock() - since
            key = (h, tuple(sorted(c["name"] for c in checks)))
            done = (str(d.get("state") or "").upper() in ("MERGED", "CLOSED")
                    or v in ("failed", "cancelled", "nothing ran", "conflict")
                    or (v == "green" and seen_green == key)
                    or (v == "blocked" and age >= BLOCKED_SETTLE_S)
                    or (v == "no checks" and age >= NO_CHECKS_GRACE_S))
            if done:
                add_failures(checks, repo or repo_of_url(d.get("url")), gh_text, say)
                return answer(d, checks, {"restarted": restarted} if restarted else None)
            # A green is answered on the second look that agrees (same head, same checks): a check that a
            # just-pushed head has not created yet shows up by then, so one fast check is never "green" alone.
            seen_green = key if v == "green" else None
            if v == "green":
                gap = min(gap, CONFIRM_S)
        if d is not None:
            last = d                          # what GitHub last answered, for a wait that gives up after refusals
        if clock() - start + gap > timeout_s:
            seen = d if d is not None else last
            checks = checks_of(seen.get("statusCheckRollup")) if seen else []
            a = answer(seen, checks, {"gave_up": "%d min" % round((clock() - start) / 60)})
            if seen is None:
                a["verdict"] = "unknown (GitHub kept refusing for its rate limit)"
            elif d is None:
                a["stale"] = True
            return a
        sleep(gap)


def wait_run(run, repo, interval: float = DEFAULT_INTERVAL_S, timeout_s: float = DEFAULT_TIMEOUT_MIN * 60,
             gh=None, gh_text=None, clock=time.time, sleep=time.sleep, say=_say) -> dict:
    interval = max(LEAST_INTERVAL_S, float(interval or DEFAULT_INTERVAL_S))
    start, gap, d, fails = clock(), interval, None, [0]
    while True:
        d, gap = _look(lambda: read_run(run, repo, gh), gap, interval, fails, say)
        if d is not None:
            if str(d.get("status") or "").upper() == "COMPLETED":
                checks = run_checks(d)
                if not checks:
                    concl = str(d.get("conclusion") or "").upper()
                    checks = [{"name": d.get("name") or "run", "state": "ok" if concl in _GOOD else "failed",
                               "conclusion": concl.lower(), "url": d.get("url")}]
                add_failures(checks, repo or repo_of_url(d.get("url")), gh_text, say)
                return {"verdict": verdict(checks), "checks": checks, "run": run,
                        "head": str(d.get("headSha") or "")[:12], "url": d.get("url")}
        if clock() - start + gap > timeout_s:
            checks = run_checks(d) if d else []
            return {"verdict": verdict(checks) if d else "unknown", "checks": checks, "run": run,
                    "gave_up": "%d min" % round((clock() - start) / 60)}
        sleep(gap)


def pr_status(pr, repo, gh=None, gh_text=None, say=_say) -> dict:
    d = read_pr(pr, repo, gh)
    checks = checks_of(d.get("statusCheckRollup"))
    r = repo or repo_of_url(d.get("url"))
    add_failures(checks, r, gh_text, say)          # a failed check is final on its own: its log is read now
    extra = {"review": str(d.get("reviewDecision") or "none").lower().replace("_", " ")}
    try:
        rows = (gh or W.gh_json)(["pr", "list", "--base", str(d.get("headRefName") or ""), "--state", "open",
                                  "--json", "number"] + _repo_args(r))
        extra["stacked"] = [x.get("number") for x in rows or [] if isinstance(x, dict)]
    except W.GhError as e:
        say("the pull requests stacked on it were not read: %s" % e)
    return answer(d, checks, extra)


def limited(e) -> bool:
    """A refusal for GitHub's rate limit, from GitHub or from the shared pace (which words it "rate-limiting")."""
    words = str(e).lower()
    return getattr(e, "kind", "") == "rate-limit" or "rate-limit" in words or "rate limit" in words


def _gh_failed(e: W.GhError) -> int:
    print("gnomonkit: GitHub could not be read: %s" % e, file=sys.stderr)
    return EXIT_ERROR


def cmd_wait_ci(args) -> int:
    try:
        if args.run:
            a = wait_run(args.run, args.repo, args.interval, args.timeout * 60)
        else:
            a = wait_pr(args.pr, args.repo, args.interval, args.timeout * 60)
    except W.GhError as e:
        return _gh_failed(e)
    return _emit(a, args.json)


def cmd_pr_status(args) -> int:
    try:
        a = pr_status(args.pr, args.repo)
    except W.GhError as e:
        return _gh_failed(e)
    return _emit(a, args.json)


# ---- wait-job --------------------------------------------------------------------------------------------------
_USEFUL = re.compile(r"\b(?:FAILED|FAIL|ERROR|Error|Traceback|AssertionError|assert|failed|error:|panic|"
                     r"Exception|passed|RAN NO TESTS)\b")


def useful_lines(lines: list, most: int = MAX_LOG_LINES) -> list:
    """The lines worth reading from a job's output tail: the ones naming a failure or a result, then the last
    few, in their order, at most `most`."""
    lines = [ln for ln in lines or [] if ln.strip()]
    keep = {i for i, ln in enumerate(lines) if _USEFUL.search(ln)}
    keep |= set(range(max(0, len(lines) - 4), len(lines)))
    picked = sorted(keep)
    if len(picked) > most:
        picked = picked[:most - 4] + picked[-4:]
    return [lines[i] for i in picked]


def file_tail(path: str, n: int = 40) -> list:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 64 * 1024))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [ln.rstrip() for ln in data.splitlines() if ln.strip()][-n:]


def _session() -> str:
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or ""


def newest_job(Q, session: str) -> str | None:
    """This session's newest job id, waiting, running or finished; None when it has none."""
    if not session:
        return None
    state = Q.load()
    jobs = [j for j in state.get("jobs") or [] if j.get("session") == session]
    jobs += [e for e in Q.read_log() if e.get("session") == session]
    if not jobs:
        return None
    return str(max(jobs, key=lambda j: (j.get("asked") or 0, str(j.get("id"))))["id"])


def find_job(Q, job_id: str) -> tuple:
    """("live", job) while it waits or runs, ("done", log entry) once finished, (None, None) when unknown."""
    for j in Q.load().get("jobs") or []:
        if str(j.get("id")) == str(job_id):
            return "live", j
    for e in reversed(Q.read_log()):
        if str(e.get("id")) == str(job_id):
            return "done", e
    return None, None


def rerun_of(Q, job_id: str) -> str | None:
    """The id of the job that runs this one again (`queue rerun`, or the orchestrator putting it back in line),
    waiting, running or finished; None when there is none."""
    for j in list(Q.load().get("jobs") or []) + list(reversed(Q.read_log())):
        if str(j.get("rerun_of")) == str(job_id):
            return str(j.get("id"))
    return None


def wait_job(job_id: str, timeout_s: float, Q=None, clock=time.time, sleep=time.sleep, poll: float = JOB_POLL_S,
             log_file: str | None = None, say=_say) -> dict:
    """Wait until the job leaves the queue (reading the queue's own files, never GitHub), then its answer."""
    if Q is None:
        from . import jobqueue as Q
    start, told, seen, again = clock(), False, None, True
    while True:
        where, j = find_job(Q, job_id)
        if where is None and again:
            # The queue takes a job out of its state before it writes the log entry (both under its lock, read
            # here without it): look once more a moment later before calling it gone.
            again = False
            sleep(1.0)
            continue
        if where is None:
            if seen is not None:
                return {"id": job_id, "label": seen.get("label") or "job", "verdict": "dropped",
                        "note": "#%s %s left the queue without running (released or cancelled before its turn)"
                                % (job_id, seen.get("label") or "job")}
            return {"id": job_id, "verdict": "unknown", "note": "no job #%s in the queue or its log" % job_id}
        again = True
        if where == "done":
            tail = j.get("tail") or (file_tail(log_file) if log_file else [])
            if not tail and j.get("rerun_of") is not None:
                tail = file_tail(Q.rerun_output(job_id))
            rc = j.get("rc")
            a = {"id": job_id, "label": j.get("label") or "job", "rc": rc, "outcome": j.get("outcome"),
                 "verdict": "ok" if rc == 0 and j.get("outcome") == "ok" else "failed",
                 "finding": j.get("finding"), "lines": useful_lines(tail),
                 "minutes": round(((j.get("ended") or 0) - (j.get("started") or j.get("asked") or 0)) / 60, 1)
                 if j.get("ended") else None}
            if a["verdict"] != "ok":
                later = rerun_of(Q, job_id)
                if later:
                    a["rerun"] = later
            return a
        seen = j
        if not told:
            say("waiting for queue job #%s (%s, %s)" % (job_id, j.get("label") or "job", j.get("state") or "waiting"))
            told = True
        if clock() - start + poll > timeout_s:
            return {"id": job_id, "label": j.get("label") or "job", "verdict": "gave up",
                    "state": j.get("state"), "gave_up": "%d min" % round((clock() - start) / 60)}
        sleep(poll)
        try:
            Q.snapshot()                  # takes back a job whose process is gone, so the wait cannot hang on it
        except Exception:  # noqa: BLE001 - a failed tidy-up never ends the wait
            pass


def job_text(a: dict) -> str:
    label = "#%s %s" % (a["id"], a.get("label") or "job")
    if a["verdict"] in ("unknown", "dropped"):
        return "queue: %s" % a.get("note")
    if a.get("gave_up"):
        return "queue job %s: gave up after %s; it is still %s" % (label, a["gave_up"], a.get("state") or "queued")
    took = " in %s min" % a["minutes"] if a.get("minutes") is not None else ""
    first = ("queue job %s: ok (exit 0)%s" % (label, took) if a["verdict"] == "ok" else
             "queue job %s: %s (exit %s)%s" % (label, (a.get("outcome") or "failed").upper(), a.get("rc"), took))
    lines = [first]
    if a.get("finding"):
        lines.append("  " + a["finding"])
    if a["verdict"] != "ok" or not a.get("lines"):
        lines += ["  " + ln for ln in a.get("lines") or []]
    else:
        lines += ["  " + ln for ln in (a.get("lines") or [])[-2:]]
    if not a.get("lines"):
        lines.append("  (the queue kept no output for this job: pass its output file with --log)")
    if a.get("rerun"):
        lines.append("  it runs again as #%s: `gnomonkit wait-job %s`" % (a["rerun"], a["rerun"]))
    return "\n".join(lines)


def cmd_wait_job(args) -> int:
    from . import jobqueue as Q
    job_id = args.id or newest_job(Q, _session())
    if not job_id:
        raise C.CommandError("give a queue job id: this session has no job in the queue (`gnomonkit queue list`)")
    a = wait_job(str(job_id).lstrip("#"), args.timeout * 60, Q, log_file=args.log)
    print(json.dumps(a, indent=1) if args.json else job_text(a))
    if a["verdict"] == "ok":
        return EXIT_GREEN
    if a["verdict"] in ("failed", "dropped"):
        return EXIT_FAILED
    if a["verdict"] == "unknown":
        return EXIT_ERROR
    return EXIT_GAVE_UP
