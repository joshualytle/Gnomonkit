# Local agents

A local agent is a model on a machine you own, run by Ollama, that does mechanical chores so a Claude
session does not have to: sort a list, classify a set of reports, summarise long output, draft a commit
message. Gnomonkit does not ship one. It defines how its own scripts hand a chore to one, so you can
plug in whatever local-model wrapper you run and swap the model or the machine without changing
Gnomonkit.

This page covers:

1. the command contract a local agent keeps;
2. the one place Gnomonkit uses it today, the poll's wake digest;
3. how to measure an agent before you turn anything on;
4. what a local agent is and is not trusted with.

## 1. The contract

A local agent is a program on `PATH` (or an absolute path). Gnomonkit runs it without a shell, gives it fixed
arguments, and sends the input on standard input:

```text
<command> --json --job <job> --format json --task "<what to do>"   < input text
```

| Field | Meaning |
|---|---|
| `--job` | the kind of chore: `classify`, `extract`, `summarise`, `sort`, `draft`, `review`, `label` or `generate`. The program picks the agent set up for that job. |
| `--format json` | the answer must be one JSON value |
| `--task` | fixed text written by Gnomonkit, never data |
| standard input | the data. It may hold anything a finding holds; the program scrubs it before a model sees it. |

It prints one JSON object and exits:

```json
{"ok": true, "unverified": true, "answer": "<the model's JSON, as text>", "model": "small-model", "machine": "box"}
{"ok": false, "error": "no backend answered (box/small-model: not reachable)"}
```

`model` and `machine` say who answered; Gnomonkit prints them next to everything it shows from the
answer. A non-zero exit, a timeout, or output that is not this shape is a failed chore, never a crash.

What a good local-agent program does (Gnomonkit does not check these; they are why the contract is
shaped this way):

- **Agents are settings.** Each agent is a name, a model, a machine to run it on and the jobs it takes.
  Swapping a model is a settings change.
- **More than one machine.** A second computer with a GPU or enough memory is a second backend. Reach it
  over `ssh host curl http://127.0.0.1:11434/...` (key login, `BatchMode=yes`) so its Ollama keeps
  listening on its own loopback. Do not open Ollama to the network.
- **Fallback.** A backend that is unreachable, busy (a game holds the GPU, a build runs on that
  machine) or answers badly is passed over for the next. The reply names every one that was skipped.
- **Scrub first.** Credential-shaped values are replaced before any model, on any machine, sees the text.
- **Label it.** Everything a model wrote is marked unverified, with the model and machine named.

## 2. The wake digest

`dispatch.py poll` is the orchestrator's scripted watch (see the session-dispatch skill). When a wake has
several findings, a local agent can sort them before the session reads them:

```toml
# personal.toml
[dispatch]
wake_digest_command = "my-local-agent"   # "auto" (the default) = ask-local when installed; "off" or "" = off
wake_digest_min     = 3                  # findings a wake needs before it is handed over
```

`GNOMONKIT_DISPATCH_WAKE_DIGEST_COMMAND` and `GNOMONKIT_DISPATCH_WAKE_DIGEST_MIN` override the profile. A
command with fixed first arguments is a list, `["my-local-agent", "--agent", "triage"]`, or the same list
as JSON in the environment variable. A plain string is one program and is never split.

The poll asks for `--job sort` and an answer `{"order": [finding numbers], "headline": "..."}`. Then:

- the findings print in the agent's order **only when that order holds every finding exactly once**. Any
  other answer leaves the poll's own order. Nothing is dropped, merged or reworded;
- one line follows the `WAKE` line: `local digest (UNVERIFIED, <model> on <machine>): <headline>`, at most
  160 characters;
- a missing command, a timeout (120 s), a refusal or nonsense costs one `local digest skipped: <why>`
  line, and the wake goes out as it would have without it.

No Claude model is called anywhere in this path.

The same command heads the orchestrator's report digest (docs/SCRIPTED-ORCHESTRATION.md): the poll asks for
`--job summarise` with the routine reports numbered on standard input and an answer `{"headline": "..."}`, and
adds `(local summary, UNVERIFIED, <model>: <headline>)` to the digest's one wake line. The reports themselves are
never changed; a failure leaves the line without it.

## 3. Measure before you turn it on

`plugins/interjector/wake_digest_eval.py` builds wakes from invented findings whose urgency is known (the
owner's asks, then failures, then stuck work, then housekeeping), runs your command on each exactly as
the poll would, and scores the replies:

```text
python plugins/interjector/wake_digest_eval.py --command my-local-agent --wakes 40
python plugins/interjector/wake_digest_eval.py --command my-local-agent --command-arg=--agent --command-arg=bigger
```

It reports how often the order was usable, how often the most urgent finding came first, the share of
cross-class pairs in the right order, and the same two numbers for the poll's own order. It calls the
agent good enough at 95% usable, 90% first-right and 90% of pairs. Below that, set
`wake_digest_command` to `off`. Keep the numbers with your own notes, not in this repository: they describe
your machines.

## 4. Trust

| A local agent may | A local agent may not |
|---|---|
| reorder, classify, summarise or draft text that a script or a session then checks | decide anything: approve, merge, stop, delete, spend |
| see scrubbed findings, logs and lists | run anything; its answer is data, never a command |
| be wrong; every consumer has a check or a fallback | hold credentials, or send text anywhere but its own machines |

The wake digest keeps to the left column. The poll checks the order mechanically, labels the headline,
and drops the digest when it fails.
