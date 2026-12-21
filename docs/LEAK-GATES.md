# Leak gates

Gnomonkit will be public. Its contributors' private details must never enter it, not even in history.
These gates run before anything is committed and again in CI.

| Gate | Where | What it stops |
|---|---|---|
| Structure | `.gitignore`, leakcheck file rules | data files: session logs, databases, archives, keys, model weights, benchmark cases, data directories, binaries, files over 1 MiB |
| Private denylist | leakcheck, pre-commit + CI | the maintainer's own identifiers (names, products, domains, hosts, account IDs) in files, paths, commit messages and PR titles and bodies |
| Provenance | provenance_check, pre-commit + CI | evidence measured on one real setup, which names nobody: counts from someone's transcripts or prompts, "one user's" or "the owner's" data, results "on this machine", paths on a personal data drive. Added lines, commit messages, PR titles and bodies |
| Release trailers | trailer_check, commit-msg hook + CI | a commit that touches a published path without its `Origin:` and `Release-Note:` trailers (not a leak gate: it keeps the release changelog buildable). Bot commits such as dependabot's are skipped |
| Built-in patterns | leakcheck | private IPv4 ranges, home-directory paths with real user names, real e-mail addresses |
| Secret scanning | gitleaks, pre-commit + CI (full history) | credentials and tokens |
| Synthetic test data | `tests/` | tests build any private-looking string from fragments at runtime, so the test files pass the gates themselves |

leakcheck **never prints matched text**, only `path:line: category`, so CI logs can't leak the
identifiers the denylist exists to protect. It **fails closed**: with no denylist configured it exits 2.

**The one binary exception: images under `assets/`.** Binary files are blocked because their text
can't be scanned. A PNG is allowed only when it sits under `assets/` and holds nothing but pixels:
every chunk must be an image or colour chunk (`IHDR`, `PLTE`, `IDAT`, `IEND`, `tRNS`, `sRGB`,
`gAMA`, `cHRM`, `pHYs`, `bKGD`), and nothing may follow the end marker. Text, EXIF, embedded colour
profiles and private chunks can carry a hostname, a path or a prompt that no reviewer would see in
the picture, so any of them blocks the file. Re-export or strip metadata (`optipng -strip all`,
or render it fresh) rather than adding an exception.

## The private denylist

The denylist lives **outside this repository**, in the maintainer's private overlay. Format: one rule
per line, `category<TAB>regex`, `#` for comments, matched case-insensitively. Point leakcheck at it:

```powershell
# Windows (persists for new terminals)
setx GNOMONKIT_DENYLIST "C:\path\to\your-overlay\private\gnomonkit-denylist.txt"
```

```sh
# macOS / Linux
export GNOMONKIT_DENYLIST="$HOME/path/to/your-overlay/private/gnomonkit-denylist.txt"
```

CI reads it from the encrypted Actions secret `GNOMONKIT_DENYLIST` (never from this repo). Update the
secret whenever the list changes, on every repository the gates run in (with a private development
repository and a public one, both; see [RELEASING.md](RELEASING.md)):

```powershell
gh secret set GNOMONKIT_DENYLIST --repo <owner>/<repo> < $env:GNOMONKIT_DENYLIST
```

CI is kept cheap on purpose: pull requests only, drafts skipped, superseded runs cancelled, short
per-job ceilings, and a private repository runs on a self-hosted runner (see "Where CI runs" below).
Mark a PR as draft while iterating to spend nothing.

The workflow is several jobs that run side by side, so a run takes as long as its slowest job and no
single job nears its ceiling as the suite grows:

| Job | What it does | Ceiling |
|---|---|---|
| `leak gates` | leakcheck, provenance, gitleaks and the Bench dry run; the only job that reads the denylist secret | 5 min |
| `scope` | decides which heavy jobs this run needs (`scripts/ci_scope.py`) | 3 min |
| `tests (shard 1..4)` | one quarter of the suite each | 8 min |
| `dependency audit (pip-audit)` | only when the pinned CI packages change | 5 min |
| `gates` | the required check: waits for all of the above and fails unless each passed or was skipped on purpose | 2 min |

`scripts/ci_shard.py` gives each test a shard from a stable hash of its id, applied by
`tests/conftest.py` when `GNOMONKIT_TEST_SHARD=i/N` is set (for example `GNOMONKIT_TEST_SHARD=2/4 python -m pytest -q`
runs one shard locally). A test cannot fall in no shard, and `tests/test_ci_shard.py` fails if the
workflow's matrix and shard count disagree or the required job stops needing one of the others. To
change the shard count, change both the `shard:` list and the `/4` in `.github/workflows/gates.yml`.
A job that hits its ceiling shows as cancelled with nothing failing; the `gates` job says which job
was cancelled in its summary.

The leak gates run on every pull request run, edits to its title or body included. The test suite,
which is most of a run's time, runs only when the run can change its result: it is skipped when the
same commit already passed it in an earlier run (a title or body edit), and when every changed file
is Markdown outside the code directories that no test reads. pip-audit runs when the pinned CI
packages change, and weekly from `security.yml`. `scripts/ci_scope.py` makes these calls and runs the
step whenever it cannot tell. The check keeps its name either way, so a required `gates` check
always reports.

Dependabot pull requests read Dependabot secrets, not Actions secrets, so `GNOMONKIT_DENYLIST` has
to be set there too or their gates fail closed:

```powershell
gh secret set GNOMONKIT_DENYLIST --app dependabot --repo <owner>/<repo> < $env:GNOMONKIT_DENYLIST
```

Dependabot's commit messages end with `Signed-off-by: dependabot[bot] <support@github.com>`; that
public address is on leakcheck's allowed-address list, so the commit-message gate passes them.

## Where CI runs

GitHub-hosted runners are free on a public repository and paid by the minute on a private one, so the
private development repository runs its checks on a self-hosted Linux runner, and nothing lets it fall
back to hosted minutes without saying so. Every job of `gates.yml`, `plugin-scanner.yml` and the weekly
audit in `security.yml` has the same `runs-on` line, which picks:

| Repository | `CI_RUNNER_LINUX` | Runs on |
|---|---|---|
| private | set to a self-hosted runner label | that runner |
| private | unset | nothing: every job fails at once with `Error when evaluating 'runs-on' ... Unexpected value ''`, before a runner is assigned, so the run is red and costs no minutes |
| private | unset, `CI_ALLOW_HOSTED` = `1` | GitHub-hosted `ubuntu-24.04`, on purpose |
| public | unset (leave it so) | GitHub-hosted `ubuntu-24.04`, free |
| any | any, pull request from a fork | never the self-hosted runner: hosted where allowed, otherwise the same immediate failure |

Set the variables in the repository's settings (Settings, Secrets and variables, Actions, Variables) or
with `gh variable set CI_RUNNER_LINUX --repo <owner>/<repo> --body <label>`. Use a label that only the
runners meant for this repository carry. **Leave `CI_RUNNER_LINUX` unset on the public repository**:
anyone can open a pull request there, and only GitHub-hosted runners are safe for code from strangers.
The fork rule above holds even if it is set there by mistake, and `public-text.yml` and CodeQL, which
run only on the public repository, are always hosted.

A self-hosted runner needs `git`, `python3` with `venv`, `curl`, `tar` and `sha256sum` (coreutils); `gh`
is optional (without it `scripts/ci_scope.py` runs the tests rather than skip them). No step uses
`sudo`. Python packages go into a fresh venv under the job's own `$RUNNER_TEMP`; the tests' `TMPDIR` is a
new short folder of the job's own under `/tmp`, removed when the step ends; and pytest runs in its own
process group, ended afterwards. So a persistent runner keeps nothing between jobs, runner instances that
share a host never share temp folders, and a process a test left behind cannot hold a job open. `actions/checkout` cleans the workspace and never stores the job token
(`persist-credentials: false`). `tests/test_ci_runners.py` fails when a job leaves the shared `runs-on`
line, a public-only job stops being hosted, a pull-request job runs on drafts, or a step uses `sudo` or a
`--user` install.

## Local setup

```sh
python scripts/install_hooks.py      # pre-commit + commit-msg hooks
python scripts/leakcheck.py --all    # scan the whole tree on demand
```

## Rules here, evidence in the overlay

The private overlay is the personal half of the setup, and that is where anything learned from your
own use goes: the numbers from replaying your transcripts, fixtures paraphrased from your prompts,
your machine's drives and folders, incidents from your projects. Gnomonkit gets the rule that came
out of it, synthetic examples that exercise it, and PR text that describes the method. The provenance
gate catches the phrasings this kind of evidence usually takes; it is a heuristic, so it backs the
habit up rather than replacing it.

## Exceptions

If text is genuinely safe to publish but trips a rule, add a regex for it to `.leakcheck-allow`
with a comment saying why. Never weaken the denylist or the built-in patterns to get a commit through.
A line that only *looks* like real-setup evidence (a made-up example, a generic threshold) carries
`provenance-ok: <why>` on the same line.
