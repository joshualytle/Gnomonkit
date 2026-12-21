# What work costs: the cost ledger

`gnomonkit work cost` measures what a finished work item cost in plan usage, so the estimates and the
weekly planner can be learned from real finished work instead of guessed.

## The unit

Cost is API-equivalent US dollars at list price: each assistant turn priced with the effectiveness
collector's table. The rest of the usage system calls this unit weighted work. It is the unit the
limit meter converts to plan percent (docs/LIMIT-METER.md): the median weighted dollars per 1 percent
of a window.

## What counts toward an item

An item's cost is the turns of every session that worked it, subagents included, inside the time that
session held it.

- **Sessions.** Three sources:
  - dispatch records (`$GNOMONKIT_HOME/dispatch/roles.json`) started for the item with `--work`, and
    the sessions those started in turn (by `parent_id`), except one started for a different item;
  - sessions whose local work record (`$GNOMONKIT_HOME/work/sessions/<id>.json`) claimed or closed it;
  - sessions a claim marker on the item names.

  A session that only wrote a note on the item, an orchestrator for example, adds nothing.
- **Time held.** A hold starts at the session's claim. A session dispatch started for the item holds it
  from its first turn. The hold ends at the first of these:
  - its close of the item;
  - its release of the item (`work state` open or review);
  - another session's claim of the item (a hand-over);
  - its own claim of a different item.

  Claims and releases are read from the item's comment markers and from the `gnomonkit work` commands
  in the session's transcript, whichever comes first. A builder sub that holds one item all its life
  is simply its whole transcript.
- **Lost transcripts.** Claude Code deletes old transcripts. Where a session's transcript is gone, the
  limit meter's samples for that session stand in (each sample carries the session id and the use per
  model). The record is then marked incomplete.

## The ledger

`$GNOMONKIT_HOME/work/cost-ledger.jsonl`, one JSON record appended per save. It is written:

- by `work close`, after the issue is closed;
- by dispatch when a sub that was started for an item settles: it reported `done`, or its pull
  request merged;
- by `work cost REF --save` and `work cost --backfill`.

Reading folds an item's records into one. Each session keeps the highest figure ever saved for it, so
a saved cost is never lowered. A later save can add sessions, or replace a session's figure with a
larger or more complete one. A save that adds nothing is not appended.

The ledger is local and private to the user: nothing about cost is written to GitHub, because an
issue may be public.

A record:

| Key | Meaning |
|---|---|
| `v` | 1 |
| `ref`, `repo`, `number`, `title` | the item |
| `milestone`, `labels`, `size` | its milestone title, its labels other than `gk:*`, its `Size:` line (S, M, L or null) |
| `created`, `closed`, `state` | ISO times from the issue; `closed` or `open` |
| `usd`, `by_model` | the cost, and the cost per model |
| `turns`, `active_hours` | assistant turns counted; time between turns, a pause over 15 minutes counted as 15 |
| `complete` | false when a session's transcript was gone (samples stood in, or nothing did) |
| `sessions` | per session id (or 8-character prefix): `usd`, `by_model`, `turns`, `active_s`, `source` (`transcript`, `samples` or `missing`), `why` (`work`, `descendant` or `claimed`) |
| `saved_at` | when this record was measured |

## Commands

| Command | What it does |
|---|---|
| `work cost REF [--json]` | Measures the item now and shows it folded with what the ledger holds; saves nothing |
| `work cost REF --save` | The same, and saves it |
| `work cost --backfill [--repo R]` | Every closed item in R (default: the work repositories this machine has read) whose transcripts or samples still exist, saved; at most the newest 200 per repository |
| `work cost --list [--json]` | The ledger, folded, oldest close first |

## Item size

An item may carry a `Size: S`, `Size: M` or `Size: L` line in its body. It works the same way as
`Blocked by:`. The size is the reference class an estimate is learned from. Set it when the item is
opened (`work new ... --size M`) or later (`work size REF M`; `none` removes it).

## Estimates

`gnomonkit work estimate` turns the ledger into a forecast for open work. The method follows the
learned-corrections rules: one finished item is one vote, the reference class is stated, small classes
are shrunk toward wider ones, and the error is measured and shown.

- **Pool.** The ledger's finished items: closed, with a cost above zero.
- **Reference class.** For an item with a size: finished items of the same repository and size, shrunk
  toward the same size in every repository, shrunk toward every finished item. Each step mixes the
  narrower class's quartiles with the wider one's by n/(n+5), so a class of five items moves the
  estimate halfway. An item with no size uses its repository, shrunk toward everything, and is marked
  "no size".
- **Too few.** Under 5 finished items in all, no number: "too few finished items to estimate".
- **Output.** The median and the middle half (p25 to p75) in USD, the class and its n, and the same three
  as percent of the weekly plan. The conversion is the limit meter's measured weighted USD per 1% of the
  7-day window (`rate measured`); with no measured stretch, the inverse of the usage count's last
  percent-per-dollar reading (`rate carried`); with neither, USD only (`rate none`).
- **Milestones.** `--milestone M` sums the milestone's open items by resampling: each of 2000 draws takes
  one finished item's cost from every open item's class (the narrow class with probability n/(n+5), the
  same mixing), and the quartiles are of the sums. A sum of medians with a fixed band would understate
  the spread.
- **Calibration.** `--check` estimates each finished item from all the others (leave-one-out) and reports
  the median ratio error (actual over estimate, folded so twice too high and twice too low both read 2.0)
  and the share of actual costs inside the middle half (about half, when the spread is honest). Every view
  that shows an estimate shows this error; it is cached in `$GNOMONKIT_HOME/work/estimate-check.json`
  against the ledger's size and time.

| Command | What it does |
|---|---|
| `work estimate REF... [--json]` | Each item's estimate, with the measured error |
| `work estimate --milestone M [--repo R] [--json]` | The milestone's open items, summed by resampling |
| `work estimate --check [--json]` | Leave-one-out calibration over the ledger |
| `work size REF S`, `M`, `L` or `none` | Sets or removes the item's `Size:` line |

In `--json`, an estimate is `{"state": "measured" | "too few" | "empty", "usd": {"p25", "median", "p75"},
"pct": {...} or null, "rate_source": "measured" | "carried" | "none", "n", "reference_class", "classes",
"no_size"}`; a milestone's `no_size` is the count of its items without a size.
