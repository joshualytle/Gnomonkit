# The plan status file

One file holds what Gnomonkit knows about your Claude plan: its name and price, whether it includes API credit
and how much, how much of the session (5-hour) and weekly (7-day) limits is used and when each resets, when your
sign-in ends, the day you are billed and the next bill date, and an estimate of the included API credit left.
Every other part reads this file instead of working it out or relying on a note that can go stale: the
effectiveness report's share of plan, the board, `gnomonkit plan status`, the journal's cost line and the
watcher's judge (the secretary), whose automatic route reads whether the plan includes API credit from it.

```
gnomonkit plan status [--json]     every value with where it came from and how old it is
gnomonkit plan refresh [--json]    read what can be read now and write the file
gnomonkit plan set [--name NAME] [--price USD] [--bill-day N] [--credit USD]
```

The file is `~/.gnomonkit/plan-status.json` (`GNOMONKIT_HOME` moves it). Its fields are documented in
`plugins/core/hooks/gk_planstatus.py`, the one module that names them (a byte-identical copy ships in the
interjector plugin); other parts import it to read the file, and the secretary uses it for its call counter.

## Where each value comes from

Each value carries a **source** and an **as of** time:

- **product**: read from Claude Code itself.
- **user**: something you set (at onboarding, with `gnomonkit plan set`, or `gnomonkit profile set plan.*`).
- **derived**: worked out from the other values and the shipped tables.
- **unknown**: nothing could be read and nothing was set. Never a guess.

| Value | How it is obtained | When it can't be |
|---|---|---|
| Session and weekly usage, reset times | The status line's `rate_limits` input, which Claude Code gives a status-line command after a session's first reply on a subscription login. The status line step (`gnomonkit meter step`, see [LIMIT-METER.md](LIMIT-METER.md)) or the interjector's mod writes the newest reading to `plan-meter.json` whenever any session runs; the daily pass copies it with the reading's own time | unknown; a window whose reset has passed since its reading is unknown too |
| Sign-in end date | `claude auth status`, through the sign-in watch (`gnomonkit login status`) | unknown, with the reason (for example another sign-in method) |
| Plan name and tier | `claude auth status --json` (its `subscriptionType` and `planTier` fields), through the sign-in watch's own call; nothing else that command prints is kept. It wins over a different name you set when the plan table knows its tier and it was read after you set the name; your name is then shown as overridden, with its age. Else the name you set | unknown |
| Price | You set it, else the plan table from the tier (your price is set aside with your name when Claude Code's tier overrides it; setting a name without a price drops the old price) | unknown (a tier the table does not list, such as a team seat) |
| API credit included, amount | You set it (`--credit 0` for none) | unknown: never taken from a table |
| Judge route | The watcher's judge as the secretary chooses it, with its reason; recorded by the interjector's health pass | unknown until that pass runs |
| Bill day | You set it once | unknown |
| Cycle start, next bill date | Counted from the bill day on your local calendar (the judge counter keeps local days too): month lengths and leap years, and a day 29-31 falls on the month's last day in a shorter month | unknown |
| API credit left | The included amount minus what the judge counted this cycle, priced at list prices; labelled an estimate | unknown without an amount or a bill day |

### Why these are set by you

Claude Code's documentation names no command that tells a script your bill or renewal date or your API credit
balance. `claude auth status --json` does report the plan's type and tier, but those fields are not part of a
documented contract: when they are missing the plan falls back to the name you set, never to a guess. The credit
balance is shown only on the Console's billing page, and the usage and cost API reports spend, not balance, and
needs an organisation admin key. So the plan and the bill day are asked once at onboarding (skip leaves them
unknown), and the credit left is an estimate: the included amount you set minus the spend Gnomonkit's own judge
counted, which does not see any other use of the same organisation's API.

Reading the plan makes no model call: `claude auth status` is a local account query, the one the sign-in watch
already runs, so the daily pass uses none of the plan's usage. Model calls on a subscription login from a schedule
are a different matter: the secretary's headless route is an explicit opt-in for that reason, and its automatic
route never picks it.

### The shipped tables

Two small tables ship with a "checked on" date and are only a fallback:

- **Plans**: the list price per month for each individual plan tier, filling the price from the tier read from
  Claude Code (or a name you typed). Your own price always wins (an annual price, for example). Whether a plan
  includes API credit is never in this table.
- **Prices**: list prices per million tokens for the models a judge calls, to price its counted calls. A call on
  a model the table does not list is counted, not priced.

### The judge's counter

The credit estimate and the journal's cost line read the secretary's call counter,
`~/.gnomonkit/dispatch/judge-usage.json`: per day, one row per route, model and purpose (watch or trial) with
calls and, when the route reports them, input and output tokens; never any finding text. Only the `api` route
spends included credit; `headless` calls are priced for comparison and counted against the plan's usage limits;
`local` calls cost nothing it can price. A day with no row has no cost line.

## When it runs

The interjector's health check runs on its own timer and on the orchestrator's poll; each pass refreshes the plan
status file when the last refresh is a day old (it starts no process: the sign-in end and the plan come from the
sign-in watch's last pass), and records the judge's current route with it. `gnomonkit plan refresh` runs it on demand and asks Claude Code for the sign-in end when the watch has
no recent pass. `gnomonkit plan set` writes at once.

## A plan change

A change of plan name or price between two writes is one finding, "Plan changed from A to B". It is kept in the
file (`last_change`), printed by the command that saw it, shown on the board, and queued in the owner outbox for
the owner queue (the orchestrator's poll files it). A run with no change queues nothing. The effectiveness report
reads the plan history from the file on every run, so its share of plan follows the change: a plan read from
Claude Code that differs from the history's row for this month replaces that row.

## A name you set against the plan Claude Code reports

When Claude Code reports a tier the plan table knows and it differs from the name you set (or the one imported
from the old subscription file), Claude Code's reading is the plan and its price is the table's. Your name and
price stay in the file as `plan.overridden`, with when you set them, and `gnomonkit plan status` and the board
show one line saying so. The owner queue gets one finding for it, not one per pass; it takes the place of the
plan-change finding of that pass, and a different disagreement later is a new one. Your name wins while
Claude Code reports no plan or a tier the table does not know, and when you set it after Claude Code's last reading (until a newer reading disagrees). A name for the same tier typed another way ("Max (5x)", "Claude Max 5x") is the same plan, not an override; renaming the same plan keeps your price. Clear the overridden name with
`gnomonkit plan set --name ''`. API credit is never read from Claude Code: it stays what you set.

A sign-in watch pass saved before the plan was kept (an older Gnomonkit) cannot say the plan, so
`gnomonkit plan refresh` asks Claude Code again instead of using it; the daily pass waits for the watch's next pass.

## The old subscription file

Earlier versions read a hand-kept `~/.gnomonkit/subscription.json` (or the file the core plugin's
`subscription_file` option names). It is imported once: its entry in effect this month becomes your plan, with
source user and dated the first of that entry's month (not the day of the import, so a months-old entry loses to Claude Code's reading), and its rows become the plan history. Until the status file is first written, readers show the import
without writing it, so nothing changes for you on update.

## Your own status line

If you already have a status-line script, keep it and pass its input to the meter step so the usage readings reach
this file (see [LIMIT-METER.md](LIMIT-METER.md#turning-it-on)):

```sh
input=$(cat)
printf '%s' "$input" | gnomonkit meter step --quiet
# ... your own status line, reading "$input" ...
```
