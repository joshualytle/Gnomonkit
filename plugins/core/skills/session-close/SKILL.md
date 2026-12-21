---
name: session-close
description: MUST run when the user signals the session is ending ('wrap up', 'we're done', 'before I open a new session') or a handoff is about to be written; never let a session end without it.
---

> Full trigger text: MUST run whenever the user signals a session is ending - "close out", "wrap up", "we're done", "before I open a new session", "anything else before we close" - and before any handoff is written or a replacement session is dispatched. Runs the open-asks sweep first, always; then the project's own session-close checklist skill when one exists, otherwise the minimal portable close. Never let a session end without this.

# Session close is never skipped

Every session close runs a close-out discipline. Chat context does not
survive into the next session — anything not written to a file is lost.

**Step 0 — the open-asks sweep (mandatory, before any handoff, whichever
checklist runs).** Approvals and deferrals given in chat are the work
most easily lost: they get answered, then live only in this chat, a memory
file or a handoff, and no later session sees them. So before the handoff:

1. **List every ask, approval and deferral from this session**: each
   request the user made, each "yes do that" / "go ahead" / "1." answering
   a numbered decision, each "later" / "not now" / "after X". Read back
   through the conversation (and the compaction summary, if there is one);
   do not work from memory of it.
2. **Map each one to a work item**: one that exists (`gnomonkit work list`,
   then `work note` / `work next` on it) or a new one (`gnomonkit work new`).
   An ask that was finished in the session maps to "done in this session"
   with the commit or PR that did it, not to an item.
3. **State the count in the close report**: "N asks this session: X done,
   Y filed as items (refs), Z added to existing items (refs)". Any ask
   left unmapped is named there as unfiled, with the reason.

**A handoff with unfiled asks is incomplete.** Memory files, handoff
files, todo lists and compaction summaries are not tracking (see the
work-items skill); they can point at an item, never replace one.

**Step 1 — prefer the project's own checklist.** If the repo has a
session-close skill (e.g. a project's own multi-step close checklist) or a
CLAUDE.md session-close section, invoke/follow THAT — it encodes
project-specific registers this generic skill can't know. The sweep in
Step 0 and the "Work items" section of the handoff (below) still apply.

**Step 2 — otherwise, the minimal portable close:**

1. **Unverified-work register:** anything the owner still needs to
   manually verify goes into the project's tracking file (bug log, TODO,
   issue) with enough detail to run the test cold weeks later.
2. **Continuation note:** last commit SHA, what shipped (one line per
   arc), the single next item, and constraints — somewhere the next
   session will find it. Name the file with "handoff" in it: core's
   `compact_carryover` hook points the post-compaction context at a
   handoff file the session wrote, alongside the open PRs, running
   tasks and pending questions it extracts (see the token-efficiency skill, §11.3).
   **Work items:** for each GitHub work item this session claimed or wrote
   to (`gnomonkit work list --mine`), set its state and next step before
   the session ends: `gnomonkit work next <ref> "..."`, then
   `gnomonkit work state <ref> blocked|review|open "..."` if it is not
   still being worked, or `gnomonkit work close <ref> --note "..."` when
   it is done. The next session reads the item, not this chat (see the
   work-items skill). Then run `gnomonkit work list` and put what it
   shows in the close report, so open items whose Next step is stale are
   seen, not just the ones this session touched.
   **Journal:** close every task this session left running in the
   project's activity journal (`gnomonkit journal done --text "..."
   --left-over "..."`; `gnomonkit journal day` lists them), and a
   project's primary writes the day summary (`gnomonkit journal summary
   --accomplished ... --goal ... --waiting ... --next ...`). The owner
   reads the day from it (docs/JOURNAL.md).
3. **Follow-ups written down:** grep your own messages for "remember",
   "make sure", "when you", "don't forget" — each one must live in a
   work item (or the project's tracker), not just chat or a memory file.
4. **Version + release notes** per the project's rules, when user-visible
   changes shipped.
5. **PR opened/refreshed** for the working branch, and merged or handed
   on by the merge setting (core:ship-through-prs): a PR nobody merges and
   a merged one whose branch and worktree stay behind are both work the next
   session cannot tell from unfinished. With session-dispatch, `merge <n>`
   merges and removes the branch and worktree in one step.
6. **Paste-ready handoff note** as the final message, in a single fenced
   markdown block: picking-up-at SHA, shipped arcs, owner-state notes,
   next item, open blockers, and a required `## Work items` section
   (template below). The handoff file in step 2 carries the same section.

**The handoff's required section.** Every handoff (the file, the
paste-ready note, and a dispatch `handoff` brief) ends with:

```markdown
## Work items
- Touched: owner/name#12 (next step written), owner/name#15 (closed)
- Opened this session: owner/name#21 (deferred: <one line>), owner/name#22 (approved: <one line>)
- Asks this session: 7 (4 done in-session, 2 opened above, 1 added to #12); unfiled: none
```

A handoff without it, or with an unfiled ask that has no stated reason,
is not finished: go back to Step 0.

**At the context budget or the compaction cap, the session hands itself
off.** When core's context watch says so, this close runs because the
session is full, not because the user is leaving. With the interjector's
session-dispatch installed, the last step is yours: run the
`dispatch.py handoff <this folder> --file <the handoff> --retire <your own id>`
line the notice gives, after telling the user the new session's name.
Never end with "run /compact" or "start a fresh session from the handoff",
and never ask the user to compact, or to start or open a session: that is
the job dispatch does. Running subs are no reason to wait: the handoff
moves them to the new session and tells each one, and tells the primaries
this session orchestrates in other projects too, so never message them by
hand to announce the successor. Without session-dispatch,
say where the handoff file is.
A handoff written under context pressure names at most one or two files
to read: files read just before a compaction are re-attached after it, so
a long reading list refills the window. Hand off to the project folder,
not a worktree. If the handoff command is refused, do not retry it or
promise it again: the context watch tells the user why, where the
handoff file is and how to continue, so make sure that file is complete.
A primary that has not handed off three prompts after the notice is
handed off by dispatch itself, from the handoff file it wrote since the
notice (with "handoff" in its name); without one, nothing starts until it
exists. So write that file first, whatever happens next.
7. **Rule harvest:** anything this session taught that generalizes across
   projects → propose it for Gnomonkit core or the user's overlay (see the
   central-rules-sync skill); project-specific lessons → the project's
   skills/CLAUDE.md.
8. **Lessons from the history** (before the handoff note in step 6):
   run `gnomonkit lessons candidates --since 30d`. If it says lessons are
   off here (`memory.lessons` off, or auto with MemPalace set up), skip
   this step. Otherwise it lists the user's own
   corrections from past sessions, grouped, the most repeated first.
   Nothing in it is a lesson yet.
   - Offer the top few to the user in one short numbered list. For each,
     give a one-sentence lesson in your own words, its scope (everywhere,
     or `repo:NAME`), and the count it shows.
   - Add only the ones the user agrees to:
     `gnomonkit lessons add "<lesson>" --scope <scope> --source <session> --by agent`.
   - If `add` reports a near-duplicate, show it to the user. Then run it
     again with `--same-as L<n>` when it is the same lesson (its count goes
     up), or with `--new`.
   - Mark `--corrected` when the session you learned it from was one where the user was correcting you; the lesson
     is then shown marked, because it may record the very behaviour they corrected.
   - Never write a lesson that says an action is owner-only, or that restates a tool's refusal text or your own
     handoff note as a step for the owner, unless it carries the owner's own words with a date, for example
     `(owner, 2026-11-01: "the deploy is mine, never run it")`. Steps that need the owner's own hands or
     accounts (a sign-in, a passphrase) and file-permission facts are fine. `add` refuses the others.
   - Never add one the user did not agree to. Nothing here calls a model:
     the user's yes is the whole review.
