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
  `LOCAL_MODEL`, default `gemma4`) when `GNOMONKIT_DIGEST_COMMAND` or `LOCAL_MODEL` is set or one is
  answering, then the `claude` CLI the review uses, then patterns alone, which the page and `check` say.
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
- **A weekly workflow** (`.github/workflows/release-waiting.yml`, development repository only, also run
  by hand with workflow_dispatch) runs `status --fetch`. When the oldest waiting change is older than
  `release_after_days` in `release/config.json` (default 7), it opens an issue titled
  `Release waiting: N changes since vX.Y.Z`, or updates the open one, and closes it once nothing is
  waiting.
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
