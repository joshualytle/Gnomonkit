# The limit meter

Plans don't publish how much work one of their limit windows holds, and the windows differ by plan: some
have a rolling short window as well as a weekly one, some only the weekly one. The limit meter measures
it on your own machine, all the time, not only when you hit a limit: for each window it records what
percent is used next to how much work was done, and works out the exchange rate, **weighted work per 1%**
of the window.

*Weighted work* is the API-equivalent dollar cost of the tokens, priced from the list-price table the
effectiveness report and `gnomonkit usage` use. It is an estimate that puts models on one scale (an
expensive model's turn weighs more than a cheap one's), not a bill.

## Turning it on

Claude Code tells a status-line command what each window reads (`rate_limits`, for subscribers, after the
session's first reply). A plugin can't set your status line, so you add the step yourself, in
`~/.claude/settings.json`:

```json
"statusLine": {"type": "command", "command": "gnomonkit meter step"}
```

`gnomonkit` is the launcher `gnomonkit install-launcher` puts on your PATH; without it, use
`python "<core plugin folder>/gnomonkit.py" meter step`. The step prints a short line such as
`5h 12% · 7d 41%` as your status line.

If you already have a status-line script, keep it and call the step from it with the same stdin and
`--quiet`, so it records without printing. For example, in a POSIX shell script:

```sh
input=$(cat)
printf '%s' "$input" | gnomonkit meter step --quiet
# ... your own status line, reading "$input" ...
```

Nothing else changes: no setting, no hook. The step never fails your status line; a sample it can't
write is skipped.

The step also merges the reading into `~/.gnomonkit/plan-meter.json`, the plan reading that `gnomonkit
usage`, the queue and dispatch read. With the interjector plugin on Claude Code 2.1.287 or later, its mod
writes that file without a status line. The step is the second source, and the one to use where mods
don't run.

## What it records

Each time the status line updates with something new (the session used more, or a window moved), the
step appends one line to `~/.gnomonkit/limit-meter/samples.jsonl` (`GNOMONKIT_HOME` moves it):

```json
{"v": 1, "at": 1767225600.0, "sid": "<session id>",
 "windows": {"seven_day": {"pct": 41.0, "resets": 1767484800.0}, "five_hour": {"pct": 12.0, "resets": 1767236400.0}},
 "use": {"claude-opus-5-5": 0.4213}}
```

- `windows`: every window the status line reported, with its percent used and its reset (epoch seconds,
  rounded to the minute). A plan with only a weekly window has only `seven_day`.
- `use`: the weighted work, per model, that this session and its subagents added since the session's
  last sample, each message counted once.

No transcript text, prompt, file name or folder is copied: only numbers, model ids and the session id.
`limit-meter/state.json` beside it holds how far into each session's transcripts the step has read.

## The report

```
gnomonkit meter report [--days N] [--json]
```

Read-only. For each window, it takes every rise of the percent within one reset period (a *stretch*) and
adds up the weighted work every local session did in that time: main sessions and subagents, read from
Claude Code's transcripts, each message once. Work per 1% is that total over the points the window rose.

- **all**: every stretch, whatever the models.
- **one row per model**: only the stretches where that model did at least 80% of the work, so a model's
  row is not blurred by others running at the same time.

Each row gives the **median** (the baseline), the middle half (25th to 75th percentile), the lowest and
highest stretch, and how many stretches it rests on. `--days` (default 28; 0 for all) picks the samples;
`--json` gives every stretch as well.

Things to know when reading it:

- The percent is for your whole account. Work on another machine or in the web app raises it with no
  local work behind it, which makes that stretch look cheap; the median keeps a few such stretches from
  moving the baseline.
- The percent moves in steps, so a single stretch is coarse. The baseline settles as stretches build up.
- Claude Code removes old transcripts. Where a stretch's transcripts are gone, the report uses the
  samples' own `use` instead and says how many stretches it counted that way. That covers only the
  sessions whose status line ran the step.

## Cost per model

```
gnomonkit meter models [--days N] [--json]
```

Read-only. Which model a session runs on can move how fast you use a limit more than anything else, so
this lists, for each window and reset the meter saw (each 5-hour window, each 7-day window), the weighted
cost each model ran up in it and its share of the window's cost, from every local transcript (main and
subagents, each message once). Every figure says where it comes from:

- **measured**: a window's percent used, the plan's own reading from the samples (the highest one seen
  in that window).
- **estimated**: the weighted cost (list prices, not a bill); a model's part of the window's percent
  (the window's percent times that model's share of the cost); and, with no samples at all, the windows
  themselves, which are then UTC weeks with no percent.

It also flags a model that **uses the limit faster than its price suggests**. If the plan counted every
model by list price, each model's stretches in `meter report` would show the same work per 1%. A model
whose stretches show at least 1.5 times less work per 1% than the other stretches of the same window (at
least three stretches on each side) is named, with both figures. That is the case where a cheaper-looking
model, or a pricier one, costs more of your limit than the price table says.

## Holding queued work while a window runs hot

The interjector's `dispatch.py plan tick` reads the samples to hold queued, non-urgent subs while a window
runs ahead of its pace or the work per 1% falls well below its baseline, and never stops a running session.
Its settings (`limit_hold_margin`, `limit_hold_rate`) are in the interjector README, under Plans.

Other parts of Gnomonkit read the newest sample of each window (`limit_meter.latest()`), so they can see
how far through a window you are without a Claude Code mod.
