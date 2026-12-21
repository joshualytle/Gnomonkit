# Releasing to the public repository

Gnomonkit is developed in a private repository and published to a public one. The public repository
receives **release commits only**: one signed snapshot per release, holding the files
`release/public-manifest.txt` allows. Development history, pull requests, issues and commit messages
never cross over. Why: a repository's history, pull request text and issue text stay reachable once
public, even after a rewrite, so the only safe public history is one that never held anything else.

## One-time setup

1. **A signing key the agent cannot use on its own.** Agents run as you and can use any key that
   needs nothing from you. Use a hardware-backed key, which needs a touch to sign:

   ```sh
   ssh-keygen -t ed25519-sk -C "release signing"
   ```

   or a key with a passphrase that no agent caches. Then configure the development repository:

   ```sh
   git config gpg.format ssh
   git config user.signingkey ~/.ssh/id_ed25519_sk.pub
   ```

2. **List the key** in `release/allowed_signers` (`<noreply e-mail> <key type> <public key>`), and add
   it on GitHub as a *signing* key so public commits show as Verified.
3. **Set the denylist secret on both repositories** (`gh secret set GNOMONKIT_DENYLIST --repo <repo>`),
   so the public repository can scan contributor pull requests and posted text.
4. **Start the public lineage** once: `python scripts/release_public.py bootstrap` creates an empty
   signed root commit on `public/main` in the development repository.
5. **When the public repository is public:** protect `main` (require signed commits, no force pushes,
   no deletions) so even a mistaken push of an unsigned commit is refused.
6. **Pick where CI runs on each repository** ([LEAK-GATES.md](LEAK-GATES.md), "Where CI runs"): on the
   private development repository set the `CI_RUNNER_LINUX` variable to a self-hosted runner's label
   (without it every check fails at once rather than spend paid minutes); on the public repository
   leave it unset, so pull requests from anyone run on GitHub-hosted runners, which are free there.

## Each release

```sh
python scripts/release_public.py build 0.3.0      # signs the release commit (touch the key)
python scripts/release_public.py check 0.3.0      # gates, tests from the export, personal-content review
python scripts/release_public.py propose 0.3.0    # release PR inside the development repository
#   read the PR diff: it is exactly what the public repository will receive
python scripts/release_public.py publish 0.3.0    # signs the tag (touch the key) and pushes
```

- `check` runs leakcheck on every file and the release message, provenance on everything added since
  the last release, gitleaks over the public lineage, the test suite from the exported tree alone,
  and a **personal-content review**: a model call with no session context whose only job is to find
  text revealing a specific person, their setup, evidence from their own use, or their personal
  reasoning. Patterns cannot find personal reasoning; this review and your read of the diff can.
- A review finding blocks `publish`. Fix the text in development and build again, or, if it is a false
  alarm, record why: `release_public.py accept 0.3.0 <path:line> "<why it is safe>"`. Accepted findings
  are listed in the release PR. An accept is keyed by the file and the flagged line's text, not its
  number, so it holds when the line moves or the review words the reason differently. `check` says
  which accepts matched and marks findings that are new since the previous run. After accepting,
  `check 0.3.0 --review-only` re-runs just the review and the accept matching, without the gates or
  the export tests.
- Never merge the release PR with GitHub's button: that creates a different, unsigned commit.
  `publish` pushes the checked commit itself and the PR shows as merged.

### Choosing the number

The release number is the maintainer's choice; the tool only requires `X.Y.Z` and refuses a tag that
exists. `status` and the session-start line suggest the next patch number (0.3.0 to 0.3.1). A release
that adds whole features (new skills, new commands, a changed default) can take the next minor number
instead (0.3.1 to 0.4.0): nothing else differs between the two, as every plugin keeps its own version.

**Renaming a release that was already checked.** The release's state folder is named by its number,
and so are the accepted review findings and the recorded origins in it, so checking under a new number
starts without them. Seed the new folder before its first build: copy `origins.json` across, and copy
`state.json` with its `version` set to the new number, so `build` carries the content-keyed accepts as
it does across rebuilds. Then build and `check` again under the new number; the accepts that still match
the tree are reported as matched, and anything new is reviewed as usual.

### The changelog before signing

`build` and `check` print a plain-language list of every change since the last published tag and write
it next to the build (`changes.md` in the release's state folder): one line per commit that touches a
published path, oldest first, each with where it came from: **owner item**, **maintenance** or
**third-party review**. Commits that only bump versions or the CHANGELOG are listed in their own
section, the CHANGELOG headings the release adds are listed, and a published file that changed without
any listed commit explaining it is listed too, so nothing reaches the release unlisted.

- **Where a line comes from.** Each commit to the development repository that touches a published path
  carries two trailers in the last paragraph of its message:

  ```text
  Origin: owner item #12        (or: maintenance, or: third-party review (<who>))
  Release-Note: One plain sentence a user would understand.
  ```

  `scripts/trailer_check.py` enforces both: the commit-msg hook (`scripts/install_hooks.py`) refuses a
  commit that touches a published path without them, and the gates workflow checks every commit in a pull
  request. Bot commits (dependabot) are skipped; record their origin with `release_public.py origin`.
  Without `Release-Note:` the line is the commit subject, marked as such. The issue number after
  `owner item` is optional; commit messages stay in the development repository.
- **What users are told after an update.** Commit messages never leave the development repository, so a
  commit that bumps a plugin version also adds its notes as a file the core plugin carries,
  `plugins/core/whats-new/<plugin>-<version>[_...].json`, one per release so parallel pull requests never
  touch the same file. `python scripts/release_notes.py add --message-file <msg>` writes it from the
  message: the versions the subject names (`core 1.74.0, interjector 1.74.0: ...`), the `Release-Note:`
  and optional trailers in the same last paragraph:

  ```text
  Release-Attention: behaviour-change    (or new-refusal, or action-needed: listed first, and kept in
                                          "attention only" mode)
  Release-OS: windows                    (one or more of windows, macos, linux: the note is shown and
                                          counted only there; a change that only exists on one system)
  Release-Ask: queue.hidden_desktop windows   (repeatable: a setting this release adds that needs the
                                               user's choice, optionally only on windows/macos/linux)
  ```

  `git add` the file and commit with `git commit -F <msg>`. `trailer_check.py` (the commit-msg hook and
  CI) refuses a version bump whose file is missing or does not match its trailers. At the first session
  start after an update, core's `whats_new` hook shows the notes between the user's last seen versions and
  the installed ones, once per user per version, and asks the `Release-Ask` settings the user has not set
  ([ONBOARDING.md](ONBOARDING.md#keeping-it-up-to-date)). The notes from before this existed are in one
  seeded file, written by `release_notes.py seed <last release tag> <ref>` with the hand marks in
  `scripts/release_notes_seed.json`.
- **A commit without an origin** shows `origin not recorded`. Record it without rewriting history:
  `release_public.py origin 0.3.0 <sha> "maintenance"`. The record sits beside the build and survives a
  rebuild.
- **Enforcement.** `propose` and `publish` refuse while any origin is unrecorded, while a changed file
  has no listed commit explaining it (the source does not descend from the last release), or when `changes.md` is
  missing, was written for another build, was edited, or no longer matches what git says (run `check`
  again and re-read it). `propose` puts the list in the release PR; `publish` prints it right before the
  tag is signed.

### Reading the diff: the triage page

A release can add hundreds of hunks and most could never hold anything private. `check` (or
`release_public.py triage 0.3.0` on its own) scores every added hunk 0-100 for the chance it reveals a
person, their setup, evidence from their own use, or their reasoning, and writes a review page under the
release's state folder (`triage.html`, the path is printed). Read that instead of the whole diff.

- **Scoring.** Cheap signals (first person, measured-looking numbers, paths, hostnames, dates, quoted
  speech, names, and what leakcheck's own patterns almost flag) give a pattern score, halved for code.
  Quoted speech and capitalised word pairs count for nothing in code files, where nearly every hunk has
  them. A model with no session context adds a judgement and a short reason; its prompt says the
  project's own files, settings keys, commands, environment variables, integrations and placeholders are
  public. A model score at or above the threshold is only a claim: a second pass asks the model to quote,
  verbatim, the private string. If the quote is not in the hunk, or is one of the project's own terms (a
  file in the repository, a settings key, a flag, a command, a public service, a placeholder), the model
  score is set aside and the pattern score stands; otherwise the larger of the two counts. The page
  header states the scorer, how many hunks the first pass kept and the second confirmed, and the
  precision and recall of the same scorer on `scripts/triage_fixtures.py` (made-up negatives of the
  shapes that fooled earlier scorers, and positives), so you can see how far to trust it. `--scorer auto` uses, in order, the command in
  `GNOMONKIT_TRIAGE_COMMAND` (prompt on stdin, answers on stdout), a local model (Ollama on loopback;
  `LOCAL_MODEL`, default `gemma4`) when one is answering, then the `claude` CLI the review uses, then patterns alone, which the page and `check` say.
  A missing model never blocks the triage; the personal-content review above still gates the release.
- **The page.** Only hunks at or above `--threshold` (default 40) are shown, highest first, each with the
  scorer's reason and Clean / Private: remove / Reword. Below them, every hidden hunk is listed by file
  and line behind a Show hidden toggle, so nothing is dropped silently.
- **Marking Private.** `release_public.py reject 0.3.0 <path:line> "<why>"`, or
  `reject 0.3.0 --feedback FILE` with the page's Copy feedback block (Private and Reword both count).
  The mark is tied to the hunk's exact text: `check` and `publish` fail while that text is in the
  release, and it clears once the text changes and the release is built again.
- `check --skip-triage` leaves the scoring out.

## Keeping public current

Merged work reaches users only when it is released, so the gap between development and the public
repository is reported in three places. None of them builds, signs or publishes anything; releasing
stays the manual steps above.

- **`python scripts/release_public.py status`** compares the source ref (`source_ref`, e.g.
  `origin/main`) with the last release: the tip of `<dev_remote>/<public_branch>` and the newest
  `vX.Y.Z` tag on it. It counts only commits that touch a path the manifest publishes (a commit outside
  it never reaches the public side), lists the CHANGELOG headings added since the release and each
  plugin's version on both sides, and ends with one line:

  ```text
  3 public-facing changes since v0.3.0 (oldest 9 days ago); next release 0.3.1: run release_public.py build 0.3.1
  ```

  It reads local refs only; `--fetch` fetches the development remote first and reads the public
  repository's `main` (one read-only `ls-remote`) to confirm it matches the lineage. `--json` gives the
  same as data, `--markdown` the tracking issue's body. When the published files are identical to the
  source's, the gap is zero even if commits touched them (a change and its revert).
- **A session-start line from core**, only in a checkout that has `release/config.json` (the
  development repository itself) and at most once a day per repository: when the gap is past the same
  threshold, the session sees `Release waiting: <the verdict>`. It never touches the network, so it is
  as current as the last fetch. `GNOMONKIT_RELEASE_GAP=off` silences it.

## Signing for the sync gate

Users who put Gnomonkit under the sync gate ([SYNC.md](SYNC.md)) take a release on their own only when
**every** commit since their pin is signed by a key they approved; one unsigned commit holds the whole
update for manual review. So:

- **Sign every commit on the public lineage and every tag.** `build` signs the release commit and
  `publish` signs the tag; `bootstrap` signs the root. Never push an unsigned commit to the public
  `main`, not even a fix-up (branch protection's "require signed commits" refuses one).
- **Publish the release key's public line** in `plugins/core/sync/suggested.allowed_signers`, in
  ssh-keygen's ALLOWED SIGNERS format with the git namespace:

  ```text
  <noreply e-mail> namespaces="git" ssh-ed25519 AAAA...
  ```

  Until a key is filled in, the file holds comments only and core suggests no key. Users can point
  core at another file with `[suggested] signers = "<path>"` in `~/.gnomonkit/sync/config.toml`.
  Publish the key's fingerprint (`ssh-keygen -lf <key>.pub`) where users can check it, such as the
  repository's README and release notes, so they can compare it before merging the drafted approval.

### Rotating the key

1. Make the new key (hardware-backed, as above) and add it to `release/allowed_signers` and to
   `plugins/core/sync/suggested.allowed_signers`, **keeping the old line**.
2. Release that change signed with the **old** key. Users' gates take it on their own; once they update
   core, their next check drafts the overlay pull request that adds the new key.
3. Keep signing with the old key for a release or two, so users have time to merge that pull request.
   Then sign with the new key, and drop the old line from the suggested file in a later release.
   Users remove the old key from their overlay themselves; nothing removes it for them.
4. **If a key is compromised**, don't wait: release the rotation signed with the new key (users' gates
   hold it for review, which is what they should do), and say plainly in the release notes and the
   README which key to remove from `sync/signers/gnomonkit.allowed_signers` in their overlay.

## Contributions on the public repository

Outside contributors open pull requests on the public repository. Their gates run there (file rules
and built-in patterns; a fork's run has no secrets). Accepted changes are ported into development and
reach the public repository in the next release; the contributor is credited in the PR that ports it,
and their pull request is closed with a link to the release.

## What is published

`release/public-manifest.txt` is an allowlist: a path not listed stays private, so a new file is
private until someone adds it. Design docs, plans and `CLAUDE.md` stay private; the benchmark is
published, its results are not (rounds land in the user cache, outside any repository).
