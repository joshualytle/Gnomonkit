# Agent jobs: small recurring jobs on Claude Managed Agents

`gnomonkit agent-jobs` runs small, repeating, light-model jobs as [Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview) sessions billed to an API key. Examples are triaging a queue, writing a morning brief, and summarising dependency alerts. Their work then stops counting against a Claude subscription. Builders, orchestrators and interactive sessions stay where they are.

A job that needs no model stays a plain script. Moving it here would only add cost.

## How a run works

1. **Gather.** The job's `input.command` runs locally with no model, and its output is the job's input.
   - The API key is removed from the command's environment.
   - The output is cut to `max_chars`, and credentials are scrubbed out of it (the history scrubber's rules).
   - If the command prints nothing, the run stops there as `nothing`, and no session starts.
   - If the command fails, the run is `failed`. A failure is never treated as an empty answer.
2. **Check the cap.** The job runs only when this month's spend (UTC) plus the job's `max_cost_usd` stays within the monthly cap. Otherwise it is `refused`, and the board says so. With no cap set, nothing runs.
3. **Run.** The runner reuses the job's environment and agent; both are created once and updated only when the definition changes. It then starts a session with:
   - the job's prompt plus the gathered text, fenced and labelled as data;
   - a platform budget of `max_cost_usd`, so the platform stops the session at that spend. It may overshoot by at most one model request.

   The runner waits until the session settles:
   - Any tool call that asks for approval is denied, since nobody is watching.
   - A session still running after 10 minutes is interrupted.
4. **Record.** Every run is recorded, refused and failed runs included:
   - the answer goes to `~/.gnomonkit/agent-jobs/results/<job>/`;
   - the run's list cost goes to `ledger.jsonl`;
   - the board's summary is rewritten in `board.json`.

   The interjector board shows an **Agent jobs** section with:
   - one line of spend against the cap;
   - refusals and failures in full;
   - each job's last result, folded.

## Least privilege

- **Tools.** A job has no tools unless it lists them under `[tools] enabled`, from bash, read, write, edit, glob, grep, web_fetch and web_search. Every other tool stays off.
- **Network.** The environment's network is `limited`. Its allowed hosts are the job's `[network] allowed_hosts`, and the default is none. Package managers and MCP servers are off.
- **Gathering.** The session runs in Anthropic's cloud container and cannot see your machine. Everything it needs is gathered locally first, so the gather command is what decides what leaves the machine. Keep it to what the job needs.

## A job definition

One TOML file per job, in the folder the `agent_jobs.folder` setting names (`GNOMONKIT_AGENT_JOBS_DIR` overrides it). Keep this folder in your private overlay.

```toml
name = "daily-brief"                 # lower-case letters, digits, dashes
description = "One short morning summary of open work"
model = "claude-haiku-5-5"           # the default
effort = "low"                       # optional
schedule = "daily 07:30"             # hourly | every 6h (N divides 24) | daily HH:MM | weekly mon HH:MM (local time)
max_cost_usd = 0.10                  # the session's budget; 0.01 to 5
system = "You write short, plain summaries."
prompt = "Summarise what changed and what needs a decision. At most ten lines."

[input]
command = ["python", "gather_brief.py"]   # runs in this folder; its output is the input
max_chars = 40000
timeout_s = 120
skip_if_empty = true

[tools]
enabled = []

[network]
allowed_hosts = []
```

## Commands

| Command | What it does |
|---|---|
| `gnomonkit agent-jobs list` | Shows the jobs and when each is next due. |
| `gnomonkit agent-jobs run JOB [--dry-run]` | Runs one job now. `--dry-run` gathers the input and prints the message, with no API call. |
| `gnomonkit agent-jobs due` | Runs every job whose slot has come. The schedule runs this. |
| `gnomonkit agent-jobs status [--json]` | Shows this month's spend, the cap and each job's last run. |
| `gnomonkit agent-jobs cap USD` | Sets the monthly cap. Terminal only. |
| `gnomonkit agent-jobs install` / `uninstall` | Turns the schedule on or off. |

## Scheduling

`install` registers one task that runs `agent-jobs due` every 15 minutes:

- **Windows:** a Scheduled Task named "Gnomonkit agent jobs". It runs as the current user with limited rights, with no window and one instance at a time.
- **Linux:** a systemd user `.service` and `.timer`.

The task runs a small launcher in `~/.gnomonkit/agent-jobs/`. The launcher finds the installed core plugin at run time, so a plugin update does not break it.

A job runs once per slot. The slot is stamped, not the finish time, so a job is never pushed a whole tick late. Missed slots are not made up one by one: after a day off, a daily job runs once. A refused or failed slot is not retried every tick; the next slot tries again. To retry sooner, run `agent-jobs run JOB`.

## The API key

The runner reads the key from one of two places:

1. **The Windows Credential Manager entry `gnomonkit-agent-jobs`.** Create it in a terminal:

   ```
   cmdkey /generic:gnomonkit-agent-jobs /user:api /pass
   ```

   `cmdkey` prompts for the key, so it never appears on a command line or in shell history.
2. **The environment variable `GNOMONKIT_AGENT_JOBS_KEY`** (Linux, or as a fallback).

The key is never printed, logged or written to a result. Error text has it masked.

Use a key from a Console workspace of its own with a spend limit. That limit is a second cap, and it keeps other uses of the same organisation's credits apart.

## The cap

The cap lives in `~/.gnomonkit/agent-jobs-cap.toml` and is set only with `agent-jobs cap`. That command runs only in a terminal where you type the confirmation, so an agent's shell cannot run it. The core guard hook also blocks agents from editing the file or running the command.

The monthly spend is the sum of each session's reported list cost. If a cost cannot be read, the run counts the job's full `max_cost_usd`.

## Cost

Sessions are billed at the model's token rates plus a small charge per hour of running time. A Haiku job with a few thousand tokens in and a few hundred out costs well under a cent per run. The ledger holds the real figures, and `status` and the board sum them.
