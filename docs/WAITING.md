# Waiting for CI and queue jobs: `wait-ci`, `pr-status`, `wait-job`

A session that waits for a pull request's checks or a heavy job by sleeping and looking again spends a model
turn, at its full context, on every look, and reads the same checks and logs many times over. These three
commands do the waiting in a plain process and hand the session one short answer. Run a waiting one in the
background (Claude Code's `run_in_background`): the session ends its turn or does other work, and is woken once,
when the command exits.

| Command | What it does |
|---|---|
| `gnomonkit wait-ci [PR] [--repo OWNER/NAME] [--interval S] [--timeout MIN] [--json]` | waits until every check on the pull request's **current** head is final, then prints one answer: green, or each failed check with the failing test names read from its log; and whether GitHub says it can merge, and why not |
| `gnomonkit wait-ci --run ID [--repo OWNER/NAME]` | the same for one workflow run: its jobs, and the failing tests of each failed job |
| `gnomonkit pr-status [PR] [--repo OWNER/NAME] [--json]` | the same answer now, without waiting, with the review state and the open pull requests stacked on it (based on its branch) |
| `gnomonkit wait-job [ID] [--log FILE] [--timeout MIN] [--json]` | waits for a heavy-job queue job ([QUEUE.md](QUEUE.md)) to finish, then prints its exit code and the last useful lines of its output. Without an ID: this session's newest job |

With no PR number, `wait-ci` and `pr-status` use the pull request of the current branch.

## The answer

```
PR #7 at 1a2b3c4d5e6f: FAILED: tests (1)
  tests (1): tests/test_alpha.py::test_one, tests/test_alpha.py::test_two[case-b]
merge: not mergeable: blocked by a required check or review
```

The failing test names come from the runners' own summary lines in the job's log (pytest, unittest, go test,
jest and vitest, and mocha-style numbered failures after the runner's "N failing" line); a log with none gives
the step's `##[error]` lines instead (GitHub may print them as `***[error]` when it masks a secret), and an error
line that only gives the exit code comes with the three lines before it. A log that names nothing says so, and
an empty or expired log says that. The log itself is never printed. A check from another CI service (not GitHub
Actions) is named with its link.

**Green** needs all of these: every check on the head is final and none failed; at least one check really ran
(a rollup of only skipped or neutral checks, such as a draft whose workflows skip drafts, is "NOTHING RAN");
GitHub has worked out the merge state (while it reads UNKNOWN the answer is "not final"); GitHub does not block
the merge with every check passed and no review asked for (that usually means a required check has not reported
yet: `wait-ci` keeps looking for ten minutes, then answers "not final"); and a second look a minute later agrees
(same head, same checks), so one fast check on a just-pushed head is never green on its own. A green answer
counts skipped checks apart: "green (3 check(s) passed, 2 skipped)". A pull request that conflicts with its base branch
is answered "CONFLICTS" on the first look, whatever its checks say (they may never run on it), with exit 1. A
green that GitHub blocks only for a review says "waiting for a review before it can merge" (exit 0: the checks
passed).

| Exit | Meaning |
|---|---|
| 0 | green (wait-job: the job exited 0) |
| 1 | a check failed, or the pull request conflicts with its base branch (answered on the first look, whatever its checks say) (wait-job: the job failed, or left the queue without running) |
| 2 | not final: gave up at the time limit, still pending (`pr-status`), no checks, or checks passed with the merge state not settled |
| 3 | GitHub or the queue could not be read, or there is no such job |
| 4 | nothing ran: every check was skipped or neutral |

## How it waits

- **GitHub calls go through the shared pace** every Gnomonkit command uses (`hooks/gk_ghpace.py`), never around
  it, and are never answered from the shared read cache (the answer decides what the session does next).
- **One call per look.** `gh pr view` returns the head's checks with the pull request, so a look is one call.
  The first look is at once (a finished run answers straight away); then one look every `--interval` seconds
  (default 120, never less than 60), and one confirming look a minute after the first green.
- **Logs are read once,** only for the checks that failed, when the wait ends. `pr-status` reads a failed
  check's log at once, even while other checks still run (a failed check is final on its own), and reads the
  stacked pull requests with one more call.
- **A rate limit backs off.** A look GitHub (or the pace) refuses for the rate limit doubles the interval, up
  to 15 minutes, and says so on stderr.
- **A passing failure is tried again.** A look that fails for a passing reason (offline, a timeout, an answer
  that is not JSON) is said and tried again after the interval; the third in a row ends the command with exit 3.
  Not logged in, gh missing and not found end it at once.
- **A push restarts the wait** for the new head, and the answer says the head moved.
- **A head with no checks** after ten minutes is answered "no checks reported for this head".
- **A time limit** (`--timeout`, default 90 minutes for `wait-ci`, 180 for `wait-job`) ends the wait with
  "gave up after N min" and what it saw last. A single look can itself wait for the shared pace (up to its
  `pace_max_wait`, 90 s by default), so the wait can run past `--timeout` by about that much.

`wait-job` reads only the queue's own files (`queue/state.json` and `queue/log.jsonl` under the Gnomonkit home),
every ten seconds, and takes back a job whose process is gone the way `queue list` does, so a crashed job ends
the wait. A job it saw waiting that leaves the queue without a log entry (released or cancelled before its turn)
is answered "left the queue without running"; a job it cannot find is looked for once more a second later (the
queue drops a finished job from its state just before it logs it). A failed or stopped job that runs again under
a new id (`queue rerun`, or the orchestrator putting it back in line) is named with the `wait-job` command for
the new id. A `--kind test` job's last 40 output lines (colour codes removed, each cut to 200 characters) are
kept in its log entry (`tail`), so `wait-job` can show them; for another kind of job, pass its output file with
`--log`.

## What they never do

They only read. They never re-run, start or cancel a workflow (the CI-runner guard forbids that) and never
merge: merging stays with session-dispatch's `merge <n>`.

## Where sessions are told

The GitHub section of every dispatched session's brief names `wait-ci` and `pr-status` in place of sleeping
and checking again; the heavy-jobs section names `wait-job`; the turn-end nudge and the session-dispatch
skill name both.
