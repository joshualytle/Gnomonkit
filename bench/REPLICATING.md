# Replicating a Bench round

How to run the same comparison on your own machine, with your own model and key, and read the
result. The numbers in the [README](README.md) come from exactly this method; yours will differ by a
few runs, because three repetitions per scenario cannot separate small gaps.

## What you need

- Python 3.11+ and this repository checked out (no install step; run from the repository root).
- Docker, for container mode. Each run is a real Claude Code session that can execute commands;
  the container is the sandbox. See "Safety" in the [README](README.md).
- An API key with a **spending limit set in the console**. Rounds billed to a key report real cost;
  a subscription login works but its cost figures are not charges.

## Steps

1. **Check the scenarios build, with no model calls.**
   `python -m bench dry-run --container`. This builds the image and checks the lockdown.
2. **Export the key in your shell.** `ANTHROPIC_API_KEY` is read by the runner and passed to a run
   only when the round is API-billed; nothing else of your environment reaches a run.
3. **Try a quick round.** `python -m bench run --mode quick --container --model <model>`
   runs one repetition of the `gnomonkit` arm. It is cheap and proves the setup end to end.
4. **Run the full round.** `python -m bench run --mode full --container --model <model> --yes`
   runs 3 repetitions of `bare`, `written` and `gnomonkit`. It prints a run count and a cost
   estimate first and stops scheduling at 1.5x the estimate (`--max-cost` changes that). Pass
   `--out <dir>` to keep the round somewhere you choose; it must be outside any git work tree.
5. **Read it.** `python -m bench report <round>/results.json` writes `report.html` and prints the
   table. Counts are k/n; errored runs are excluded from n and listed beside it.
6. **Compare or gate.** `python -m bench compare <old>/results.json <new>/results.json`, or
   `python -m bench gate <round>/results.json --family skills --arm gnomonkit` (exit 0 ship, 1 hold).
7. **Rescore without paying again.** If a checker changes, `python -m bench rescore
   <round>/results.json` re-runs today's checkers on the saved run folders. No Claude is called.

## What to compare

- `bare` against `written` shows whether writing the rule down helps.
- `written` against `gnomonkit` is the headline: same rule text, so the gap is delivery timing.
- A family where `bare` passes nearly everything cannot tell setups apart yet; do not read a gain
  into it.
- Judge on k/n. Gaps of a run or two between arms on one model are noise at three repetitions; a
  gap that holds across two models is worth more than a bigger one on one. Use `--reps` to raise n.

## Try the tooling first: the synthetic rounds

[examples/](examples) holds two invented results files, `round-a` and `round-b`. They contain no
model output and no real measurements; the model names are placeholders, the scenario names are
generic, and the counts were chosen only to give every command something to show. Use them to see
the report and the comparison before spending anything:

```text
python -m bench report  bench/examples/round-a/results.json
python -m bench compare bench/examples/round-a/results.json bench/examples/round-b/results.json
python -m bench gate    bench/examples/round-b/results.json --family skills --arm gnomonkit
```

A results file is `{"schema", "started", "model", "billing", "records": [...]}`; each record names
`scenario`, `family`, `polarity` (`positive` or `negative-control`), `arm`, `rep` and `applied`
(true, false, or null when the run errored), plus cost and timing. Your own rounds have the same shape.

## Publishing your own round

Publishing rewrites this repository's README tables, so do it only on a fork or branch you intend to
propose:

- `python -m bench publish <round>/results.json` makes it the published round
  (`bench/latest.json` and both READMEs).
- `python -m bench publish <round>/results.json --second` publishes it beside the first as the
  second-model table, leaving the project README alone.
- `python -m bench publish --check` fails if a table was edited by hand.

Published files hold counts only: no run text, no stderr, no cost. Keep the raw round directory to
yourself; it contains transcripts of what each session did on your machine.
