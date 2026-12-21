---
name: review-rounds
description: Activates when a review of a pull request comes back with findings, before ordering another review round, when a second finding of the same kind turns up, and before building anything that is a security boundary.
---

> Full trigger text: Activates when an independent review (a review agent, a checker, a person) returns findings on a pull request, when deciding whether to fix and review again, when a finding repeats a kind seen in an earlier round, when a pull request has had several review rounds, and before building a change that guards something (a permission check, a sandbox, an allow-list, a secret path, a parser of untrusted input).

# Review rounds close classes, not instances

The waste this prevents: a review finds one defect, the builder fixes that one
line, the next review finds a second instance of the same kind of defect
elsewhere, and so on for four or five rounds. Each round costs a full review
and a full rebuild, and the pull request is never more correct than the last
reviewer happened to look. The defect was a **class** from the start; fixing it
one instance at a time is the expensive way to find out how big the class is.

A synthetic example: a review flags that `load_config()` opens a path without
checking it stays inside the project folder. The builder adds the check there.
The next review flags `load_cache()`, then `load_plugin()`. The class was
"paths from input are opened without one shared containment check", and the
fix that ends it is one `safe_open()` every loader goes through, plus a test
that lists every `open(` in the module and fails on one that does not use it.

## The rules

1. **A reviewer names the class, not only the instance.** Each finding says
   the line, the defect, and the kind it belongs to in a few words ("unchecked
   path from input", "error swallowed by a bare except", "time read inside
   logic"), and whether other instances exist: say where, or say they were
   searched for and not found. A finding with no class is half a finding
   (`diff-review` carries the output shape).
2. **On the second finding of one class, close the class.** The first
   instance may be a slip. The second means the design allows it. Whoever
   orders the fix (the orchestrator, or the builder reviewing their own work)
   orders a **structural fix**, one place every instance goes through, plus a
   **test that fails if a new instance is added** (a scan of the source, a
   table every caller must be in, a type that makes the bad form impossible).
   Not another patch.
3. **Cap the rounds.** A pull request gets at most three review rounds,
   unless the project's instructions set another number. After the
   cap, the work does not go to a fourth round: it is parked with what the
   reviews found, or its design is revisited on paper, and the next attempt
   starts from that.
4. **A security boundary is attacked on paper first.** Before building a
   change that guards something (permissions, a sandbox, an allow-list, what
   may read a secret, a parser of untrusted input), write the design in a few
   lines and have it attacked: every way in, every input it trusts, every
   race. Build only what survives. Review rounds on built code are the most
   expensive place to discover the design was wrong.
5. **Optional points never get their own round.** Nice-to-have findings are
   folded into the next must-fix fix or filed; a pull request whose open
   findings are all optional is ready.
6. **A small must-fix fix is confirmed by reading its diff, not by a new
   review agent.** When the fix is a few lines and its finding was precise,
   the person who ordered it reads the diff and checks it closes the finding
   (and its class, per rule 2). A fresh review is for a change of design, not
   for a confirmation.

## Why

Each review round re-reads the whole change with fresh context, so the cost of
a round is close to the cost of the first one. Closing the class turns N rounds
into one, and the test keeps the class closed after the reviewers have moved
on.

## When NOT to use this

A first review with no findings, or findings that are each unrelated one-offs
(say so: "two findings, different classes"). Pairs with `diff-review` (how to
review one change) and `verify-before-asserting` (test the fix before saying it
works).
