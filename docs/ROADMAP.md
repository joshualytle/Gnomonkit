# Roadmap and the week

`gnomonkit work roadmap` shows each product's milestones as a timeline with estimates; `gnomonkit work
week` is the owner's pick of what this week should go to, checked against what is left of the plan. Both
read the estimates in docs/WORK-COST.md and show their measured error.

## Products

A product is a repository. The list is derived from what Gnomonkit already knows, with no registry of its
own: the repositories in `projects.repos`, `work.repo`, the folders in `dispatch.plan_projects`, the
folders with a usage share (docs/QUEUE.md) and the project folders dispatch has started sessions
in. A folder becomes its git remote's repository. Each product lists the sources that named it.

## The roadmap

`gnomonkit work roadmap` (this folder's repository), `--repo R`, or `--all`. For each product:

- **Milestones in order** (due date, then number): due date, open and closed counts, open or closed, and
  the milestone's estimate (its open items resampled). Closed milestones older than four weeks are left
  out.
- **Open items** under their milestone: state, holder (the session holding the claim), open blockers
  (the `Blocked by:` line), size and estimate. Items in no milestone are listed after the milestones.
- **Timeline.** Each open milestone shows its due date and, when the estimates allow, the week its work
  would end if the open milestones ran end to end at the product's weekly percent, the rest of this
  window first. A projected week is marked "projected", and "late" when it starts after the due date.
  The product's weekly percent is its usage share of the weekly plan when shares are set, else an even
  split across the products; the view says which. With no plan rate or too few finished items there is
  no projection, and the reason is shown.
- **History.** The last four weeks: items closed each week and their real cost from the ledger, with how
  many of them the ledger holds.

GitHub reads are bounded: at most 12 products, 200 open and 100 recently closed items each, three calls
per repository, run in parallel and cached for ten minutes in `$GNOMONKIT_HOME/work/roadmap-cache/`
(`--fresh` skips the cache). A repository that cannot be read is named with the error; when an earlier
copy exists it is shown, marked with when it was read.

## The week

The week is the plan's 7-day window when the limit meter has a reading, else the ISO week. Picks are
kept per week in `$GNOMONKIT_HOME/work/week-picks.json`.

| Command | What it does |
|---|---|
| `work week` or `work week show [--fresh] [--json]` | The picks, per-product subtotals, the total against what is left of the plan and of the owner's overall ceiling, the verdict, and the real cost so far |
| `work week suggest [--repo R] [--json]` | Read only: open, unclaimed, unblocked items in milestone order, one product at a time, until the estimates reach what is left, each product held to its weekly percent |
| `work week pick REF...` | Owner only: add items to this week |
| `work week unpick REF...` | Owner only: remove them |
| `work week clear` | Owner only: empty this week |

The verdict: **fits** when the total's p75 is within what is left, **tight** when only the median is,
**over** when the median is more, **unknown** with no plan reading or rate. What is left is the lower of
the window's remainder and the remainder below the overall ceiling (`gnomonkit usage`), when one is set.

A pick is the owner's priority for the week, not an order to start anything. An agent may run `show` and
`suggest` and offer the suggestion; it never picks, and it starts work only as it would without a pick.

### Owner only

`pick`, `unpick` and `clear` run only from a terminal the owner types in, like `gnomonkit usage`: an agent's
shell has no terminal and is refused. The grants guard also blocks agents from the picks file and from
these commands. The board page posts the same actions through its token-checked server, which passes
`--from-board` with the board token in the environment; without the token the flag is refused. Every
change is logged to `$GNOMONKIT_HOME/work/audit.jsonl` (`week-pick`, `week-unpick`, `week-clear`, with
`via`: terminal or board).

## JSON contract

Version 1. Fields are added, never renamed or removed, within a version. Times are ISO 8601 UTC; dates
are `YYYY-MM-DD`. An estimate is the shape in docs/WORK-COST.md (`state`, `usd`, `pct`, `rate_source`,
`n`, `reference_class`, `no_size`, and `items` for a sum), or `null` for a closed item.

`work roadmap --json`:

```
{"v": 1, "generated_at": TIME,
 "week": {"id", "start": TIME, "end": TIME, "source": "plan window" | "ISO week", "used_pct": number | null},
 "rate": {"usd_per_pct": number | null, "source": "measured" | "carried" | "none", ...},
 "calibration": {...}, "error_text": "one line, the measured error",
 "products": [{
   "repo", "folders": [path], "sources": [text],
   "weekly_pct": number | null, "basis": "share" | "even split" | null, "basis_text",
   "milestones": [{"number", "title", "plan": slug | null, "due": DATE | null, "state": "open" | "closed",
                   "open", "closed", "estimate": ESTIMATE, "items": [ITEM],
                   "timeline": {"due": DATE | null, "projected_week": DATE | null, "projected": bool,
                                "late": bool, "why": text | null}}],
   "unplanned": {"items": [ITEM], "estimate": ESTIMATE},
   "history": [{"week": DATE, "closed", "usd", "measured"}],
   "open_items", "read_at": TIME, "stale": bool, "error": text | null, "limited": bool}],
 "unreadable": [{"repo", "error", "showing"?}], "skipped": [repo]}
```

ITEM: `{"ref": "owner/name#N", "number", "title", "state": "open" | "active" | "blocked" | "review" |
"closed", "holder": session | null, "blockers": [number], "size": "S" | "M" | "L" | null, "milestone": title
| null, "estimate": ESTIMATE | null}`.

`work week --json` (and `work week show --json`):

```
{"v": 1, "generated_at": TIME, "week": WEEK,
 "picks": [ITEM + {"picked_at": TIME, "cost_so_far": usd | null}, or {"ref", "missing": true, ...}],
 "products": [{"repo", "picks", "estimate": ESTIMATE, "cost_so_far"}],
 "total": ESTIMATE,
 "plan": {"used_pct", "left_pct", "ceiling_all", "left_to_ceiling_pct", "source", "resets_at": TIME | null},
 "verdict": "fits" | "tight" | "over" | "unknown", "verdict_text",
 "rate", "calibration", "error_text", "cost_so_far", "note": "a pick is not a start order"}
```

A pick's `estimate` is filled for a closed item too (what its class says), so the total covers the whole
week; `cost_so_far` is the ledger's cost for a closed item and the measured cost so far for one in
progress.

`work week suggest --json`: `{"v": 1, "week", "suggested": [ITEM + {"repo"}], "left_pct", "already_picked_pct",
"after_pct", "how", "note"}`.
