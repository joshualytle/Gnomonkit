# Memory use with many sessions

Every open session, editor window and worktree costs memory, and most of it is not the session
itself but what it starts: MCP servers, language servers, editor helpers. This page says what grows,
how to see it, and how to keep it from growing.

## See it

`gnomonkit ram` shows free memory (and on Windows the commit charge, below), the biggest process groups and
each Claude session's share.
`gnomonkit ram --clean` is a dry run of a cleanup (finished background sessions, orphaned language
and MCP servers); `--apply` carries it out. From a terminal it just runs; off a terminal (an agent's shell) it
also needs `--yes`, which an agent passes only when you approved that cleanup in the conversation.

## Commit charge

On Windows, free RAM is not the whole story. Each process *commits* the memory it may use, and the
system only promises commit up to the **commit limit**: RAM plus every page file. When commit runs
out, a new program (or a new session) fails to start, or a running one fails to grow, even with
gigabytes of RAM free, because most committed memory is never touched and so takes no RAM.

`gnomonkit ram` shows, on Windows:

- **Commit: used of limit, free.** What is promised, the ceiling, and what is left. It warns when
  free commit is below the floor, the `ram.commit_floor_gb` setting (default 4 GB; 0 turns the warning
  off): `gnomonkit profile set ram.commit_floor_gb=8`. `gnomonkit ram --health` prints the same check
  as one line and exits 1 when commit is low.
- **Each process group's private commit**, beside its working set. A group with a small working set
  and a large private commit has reserved much more than it uses; ending it gives the commit back.
  Close or stop what you do not need (`gnomonkit ram --clean` shows what a cleanup would stop).
- **Not accounted to any process.** Commit used minus every process's private commit: the kernel's
  pools, drivers, shared memory sections and processes this account cannot read. A large or growing
  share here usually means a driver or a program holding shared memory; a restart gives it back,
  and an updated driver can stop it growing again.
- **The page file setting**: system managed, a size set by hand, or none, with each file's size now
  and how much of it is used. The limit grows only with RAM or the page file. If commit runs low
  often, let Windows manage the page file size, or set a larger maximum, in System Properties >
  Advanced > Performance Settings > Advanced > Virtual memory (it needs administrator rights and,
  for a smaller file, a restart). Gnomonkit only reads this setting; it never changes it.

### Finding what holds the commit

When most of the commit is "not accounted to any process", a normal shell cannot see where it goes: virtual
machines (`vmmem`), protected processes and kernel pool tags read as zero without administrator rights.
`gnomonkit ramwatch diagnose` asks the memory watch's elevated task for a fresh breakdown and prints it:
no paste and no administrator prompt, because the task is already elevated (see
[the breakdown](#why-commit-is-high-the-breakdown)). Only when the task is not installed, or does not
answer, it prints what a normal shell can read, then one command that runs a read-only diagnostic elevated
(one administrator prompt). That script lists each Hyper-V VM's assigned and demanded memory, `vmmem`, WSL
and Docker with any `.wslconfig` limit, every process's private commit and handle count (protected ones
included), the kernel pools by tag, and the page file's size and peak. The report is saved under
`~/.gnomonkit/ram/`.

The usual causes:
- **A VM with dynamic memory and a high maximum.** Lower its maximum in Hyper-V Manager (VM >
  Settings > Memory).
- **WSL 2 or Docker Desktop without a limit.** Set `memory=` (and `swap=`) under `[wsl2]` in
  `%USERPROFILE%\.wslconfig`, then run `wsl --shutdown`.
- **A handle leak.** One process holds hundreds of thousands of handles and the paged pool grows, often
  under the `Toke` tag. Restarting that process gives the memory back; an update usually stops the leak.

## The memory watch

`gnomonkit ramwatch` keeps memory in check on its own: a scheduled task runs a short script every
`ram.watch_minutes` (5) with no model turn. Each pass:

1. **Samples** free physical memory, the commit charge against its limit and the biggest process groups
   into a rolling log, `~/.gnomonkit/ram/watch.jsonl` (`ram.log_keep` samples).
2. **Trims** when physical memory in use reaches `ram.trim_used_pct` (85): it empties every working set,
   flushes the modified list and purges the standby list (`ram.trim_steps`), as a RAM tool does by hand,
   at most once per `ram.trim_cooldown_minutes`. Trimming needs administrator rights, so only the
   elevated task trims. The code calls Windows directly; nothing is downloaded. A trim frees physical
   memory but not commit.
3. **Reaps** helper processes that are provably left over: names on `ram.reap_names` older than
   `ram.reap_min_age_minutes`, in your own desktop session. A process counts as left over only when its
   command line names a worktree folder that no longer exists, or when its parent is gone and it is a
   language server, an MCP server or a test runner. A shared MCP copy, a Claude session, an editor or a shell
   is never stopped. `ram.reap` is `dry-run` by default: each candidate is logged to `ram/reap.jsonl` with
   its proof, and nothing is stopped until you set it to `on`.
4. **Holds heavy jobs.** It writes `ram/pressure.json`. While memory is still over a threshold after the
   trim (physical, commit at `ram.commit_hold_pct`, or free commit under `ram.commit_floor_gb`), the
   heavy-job queue holds heavy jobs, and `dispatch.py list` prints one `memory:` line. Light jobs still
   run. When nothing is running, the first job in line still starts after `queue.alone_after_minutes`, so
   a machine that stays over the line does not stop every job forever. A reading older than three passes
   is ignored, and `dispatch.py list` says the watch has stopped.
5. **Alerts** only when the trim did not bring memory back under the thresholds, or when there was nothing
   to trim with. It alerts at most once per `ram.alert_cooldown_minutes`, through the same alert command
   dispatch uses (the profile's `[dispatch] alert_command`). The alert is also kept in `pressure.json` and
   shown by `gnomonkit ramwatch status`.

Install it once, yourself, from a normal terminal: `gnomonkit ramwatch install`. Type `yes`, then accept the
administrator prompt. The task runs from logon, elevated, without a window, one pass at a time.
`gnomonkit ramwatch install --remove` takes it away. `gnomonkit ramwatch tick --dry-run` shows what a pass
would do and changes nothing.

### Why commit is high: the breakdown

The watch does not only say that commit is high, it records why. On every pass within
`ram.explain_margin_points` (5) of the commit hold line, and on the pass after `ramwatch diagnose` asked, the
task (read-only, elevated) records in `pressure.json` and `ram/why.json`:

- the commit charge against its limit, and the sum of process private memory;
- process private memory **grouped by program and by kind** (session, MCP server, local model, browser, test
  runner, virtual machine, editor), each with count and oldest age;
- the kernel paged and non-paged pool, and virtual machines (Hyper-V's own list when readable, plus
  `vmmem`);
- the remainder **no process accounts for**; when it, or the pool, is at least `ram.explain_large_gb` (4),
  also the pool's top tags (elevated, read-only);
- **leftover helpers**: language, MCP and test-runner processes whose parent session has ended, with the
  proof. The watch only lists them; ending them stays the cleanup's job (`gnomonkit ram --clean`, with its
  interlock, and the reap setting above).

`gnomonkit ramwatch status` shows it in two lines: the biggest groups, then "N GB is not held by any process
(kernel pool X GB)" with what usually fixes it. `dispatch.py list` adds a `memory cause:` line and
`gnomonkit ram` a `memory watch cause:` line. Off Windows the pool part says "not available on this
platform". The task collects and records only: it ends no process, changes no setting and trims no more often
than before.

**Trim.** `status` shows how long ago the last trim ran, and, while memory is over a line with no trim, why
none ran (only commit is over: a trim frees physical memory, not commit; game mode; not elevated; cooldown).
When memory has been over a line for `ram.trim_overdue_hours` (24) with no trim in that time, the watch
reports it itself (status and, once a day, the alert command).

### What is eating memory over time: the history

The breakdown says why commit is high at one moment. The history says what is *growing*, so a leak is
named before the commit line is reached, not after.

Every `ram.history_minutes` (5; 0 turns it off) the pass adds one sample to `~/.gnomonkit/ram/history.jsonl`,
kept for `ram.history_keep_hours` (168): the commit charge, private memory per program (groups under 32 MB are
left out), the kernel paged and non-paged pool, the remainder no process holds and, when the pass is elevated,
the pool's top tags. Collection is read-only, like the breakdown.

From that history the watch works out growth over the **last hour, the last day and since start-up**, as a
rate (MB or GB an hour). A series counts as a climber only when it climbs steadily (most steps up, no fall
bigger than the noise) and at least 50 MB an hour; the fastest one is the suspect, with when its climb began
and its owner:

- a program: the program's name;
- a pool tag: the driver files whose binary holds the four-letter tag, found by a read-only scan of the
  drivers folder, done once per tag and kept in `ram/tag-owners.json` (needs the elevated task; without it the
  line says the owner is not resolved);
- the remainder: "no process: kernel, drivers or shared memory".

`gnomonkit ramwatch status` and `dispatch.py list` show one line, `growing fastest: <what>, <rate>, since
<when> (<owner>)`; `gnomonkit ramwatch history [--hours N] [--json]` prints the trend per window and the
fastest three growers in each.

**Alert before the commit line.** When the suspect grows faster than `ram.growth_alert_gb_per_hour` (1), or
takes more than `ram.growth_alert_share_pct` (5) of the commit limit in an hour, and memory is not yet over a
line, the pass alerts (at most once per `ram.alert_cooldown_minutes`) saying what grew, how fast, since when and
who owns it. Over a line the ordinary alert carries the same line. `dispatch.py list` shows the line when
memory is over a line, or below every line only while that alert is up. Set either setting to 0 to turn that
test off.

**After a restart** the first samples are the baseline. A restart is found from the machine's start time (the
up-time counter going back, or the computed start moving by more than two minutes); growth is measured from the
first sample after it, so the start of a leak shows and the climb before the restart is not blamed. `history`
says how many restarts the history holds.

### Start pacing: a burst of session starts

A usage-limit reset or a lifted stop wakes every orchestrator at once. Each one starts or resumes its sessions in
the same few minutes, every new session brings its own runtime, MCP servers and language servers, and their test
suites follow soon after. Several parts share one log of the sessions dispatch starts
(`dispatch/starts.jsonl`, times and names only), kept by `hooks/gk_startpace.py`:

- **Dispatch spaces starts.** Before a `claude --bg` start, dispatch waits until `dispatch.start_gap_seconds` (45)
  have passed since the last start on the machine. It says so on its error stream and records the wait in the
  plan. Ten starts take at least seven minutes, not one.
- **The queue counts new sessions.** For each session started in the last `dispatch.start_burst_minutes` (10), the
  heavy-job queue treats `dispatch.start_reserve_gb` (1) as already spoken for, the way it does for a job it has
  just started (docs/QUEUE.md).
- **Local models wait out a burst.** While `dispatch.start_burst_count` (3) or more sessions started in the last
  `dispatch.start_burst_minutes`, every local-model call Gnomonkit ships waits (`gk_localgate`), whichever device
  it would run on: a model load takes several GB at once. A scheduled task outside Gnomonkit that loads a model
  is not covered by this; give it a time away from the hour a usage window resets.
- **Primaries keep their background commands.** When the machine is critically low on memory, Claude Code stops
  an idle session's background commands, and for a primary that is its poll or a wait, the thing that wakes it.
  Claude Code's own switch for this is `CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1` in the environment the
  session starts with (setting it from inside a session does nothing). With
  `dispatch.primary_keeps_background_commands` on (the default), dispatch starts primaries with it. Subs, which
  run the heavy work, never get it. A primary that is already running gets it at its next start or handoff.

Set a number to 0 to turn that part off.

### Who grew in a burst: the burst record

The history keeps totals per program, so after a sudden burst it can say that "python" grew, not which python.
A pass makes a burst record (`ram/bursts.jsonl`) when one of these happens:

- an alert goes out;
- memory is over a line;
- the pass trims;
- physical memory or commit rose `ram.burst_jump_points` (8) percentage points since the last pass.

Apart from an alert, at most one record is made per `ram.burst_cooldown_minutes` (10). A record holds:

- the reading, and the reading before the trim when the pass trimmed. `watch.jsonl` keeps `before_trim` too,
  because the reading after a trim hides how high memory went.
- the biggest programs (`ram.burst_groups`, 5) by private memory. For each one: its process count and its
  biggest processes (`ram.burst_procs`, 3), each with its pid, private memory, command line and owner. The
  command line has its credentials scrubbed and is cut to 240 characters. The owner is the heavy-job queue job
  that started the process and the Claude Code session up its parent chain, read from the session records
  Claude Code keeps under its config folder.
- on Windows, GPU memory in total and for the biggest users, dedicated and shared, from the `GPU Process Memory`
  and `GPU Adapter Memory` counters. Shared GPU memory is system RAM that the graphics kernel holds for the card.
  No process's private bytes include it, so without this reading it shows only as memory no process holds.

`gnomonkit ramwatch bursts [--last N] [--json]` prints the newest records. The records stay in the local `ram`
folder and nothing leaves the machine.

### Game mode

While you play, nothing that opens a window or takes focus starts on your screen. On Windows queued jobs open
their windows on the agents' hidden desktop, so they keep running; elsewhere they wait for the end of play
unless they run hidden. Work with no window keeps going in the background.

**When it is on.** Game mode is on when any of these says so, and it stays on for `game.linger_minutes` (10)
after the last time one did, so a quick switch to the desktop does not end it:

- by hand: `gnomonkit ramwatch game on` (optionally `--hours 3`); `game off` ends it at once, with no linger;
- your games list: a process named in `ram.game_processes` runs;
- a game library: a running program is installed in a launcher's game library, so play is seen with nothing
  set. The libraries are found by themselves: Steam's library folders (`libraryfolders.vdf`), Epic's install
  locations (the launcher's manifests) and the Xbox app's folders (each drive's `.GamingRoot`);
  `game.library_roots` adds more folders and `game.detect_libraries` turns this off;
- load: one process, the foreground one or one installed in a game library, holds a high share of the GPU
  (`game.load_gpu_pct`) or of the whole CPU (`game.load_cpu_pct`) for `game.load_window_seconds`. The load must
  come from that one process, not the total, and names on `game.load_ignore` (browsers and players showing
  video, local model runtimes, the agents' own tools) and `game.fullscreen_ignore` never count. The state and
  `ramwatch status` name the process and the reading, e.g. `load: examplegame (GPU 78% for 90 s)`, so a false
  reading is visible at once. `game.detect_load` turns this off. Only the memory watch reads the
  load: each pass takes one sample (an idle machine costs just that), and while it is high keeps sampling
  every 15 seconds until the window is covered, so one pass tells sustained load from a spike. The guard and
  the queue only read what the watch kept. The linger covers a loading screen's dip;
- a window alone is not play: an idle launcher, full screen or not, does not turn game mode on. Only with
  `game.window_alone_counts` do these two also count by themselves: the foreground app covers its whole
  monitor (or Windows reports a full-screen Direct3D app or presentation mode; `game.detect_fullscreen`,
  `game.fullscreen_ignore`), and a launcher on `game.launchers` reports a running game (Steam's
  running-game value is built in).

**Freeing the GPU.** When the memory watch (or `game on`) first sees a spell of play, it unloads the models a
local Ollama-style server holds on the GPU: it asks `game.model_server` (`http://127.0.0.1:11434`) which models
are loaded (`GET /api/ps`) and unloads each one with GPU memory (`POST /api/generate` with `keep_alive: 0`; a
model the `cpu` mode runs with no GPU memory stays). A model server keeps a model loaded for a while after its
last use, so a caller that stops at the start of play would still leave the GPU full. The watch checks again on
every reading while play lasts: a model that came back is unloaded again, and the processes connected to the
server at that moment (Windows) are named as the ones that asked for it. Each unload is logged in
`ram/game-models.jsonl` and the last ones are kept in the game-mode state. It skips quietly when no server
answers. `game.unload_models` turns it off.

`ramwatch status` says what is on the GPU only from that check: "none is loaded on the GPU (model server checked
N min ago)" after a read during this spell showed nothing left, "still on the GPU: ..." when an unload failed,
"not checked yet" before the first read, and that the server does not answer when no read gets an answer.

**No local model on the GPU during play.** Every local-model call a shipped path makes (the poll's wake digest agent and summary, the dispatch judge, the orchestrator's situation model, the release-review summary, and the release check's scorer in the maintainers' release tooling) first asks `gk_localgate`; a test lists every model request and local-agent command in the repository and fails on one that does not. While play lasts the release check's `auto` scorer moves to the cloud model (or patterns only), asked again before every request, so play that starts part way through a run stops its local model calls too. The gate reads the game-mode state the memory watch keeps. While game mode is on, `game.local_models` decides: `skip` (the default) does not make the call and says so in plain words (the digest note, the review status), `cpu` asks an Ollama-style server for no GPU layers (`num_gpu: 0`); an external agent command, whose GPU use cannot be limited from here, is skipped in both. A state that cannot be read, or is older than 15 minutes (the watch is not running), is no reading and the call goes ahead. `ramwatch status` says which of the two applies while game mode is on.

The state is kept in `ram/game-state.json`. `gnomonkit ramwatch status`, `gnomonkit queue list`,
`dispatch.py list` and the board (a "Game mode" section) show it, its source and the jobs it holds.

**What waits and what runs.** The heavy-job queue classes every job as showing a window or not. A job shows a
window when it is started with `--window`, its kind is on `game.window_kinds` (drive, emulator), its command
starts a known launch (a game engine run, an app run to a desktop device, a headed browser, an emulator; the
table in `gnomonkit_cmds/_gamemode.py`), holds words from `game.window_commands` (`Start-Process` and the like),
or the project's recipes name it. A command marked hidden (`--headless`, `-WindowStyle Hidden`, a launch's own
no-window flag) never counts. On Windows the queue runs its jobs on the agents' hidden desktop, where their
windows never reach your screen ([QUEUE.md](QUEUE.md#windows-the-agents-open-the-hidden-desktop)), so game mode
has no window job to hold there: only the memory share below applies. Where there is no hidden desktop
(`queue.hidden_desktop` off, macOS, Linux without xvfb-run) or a job asks for the screen (`--screen`), during
play:

- a window job waits in line, and steps aside so the jobs behind it still start. With `game.window_jobs` set to
  `hidden` and a recipe for it, it runs now, hidden, instead. On Windows, when the hidden desktop is on but
  cannot be used, a window job waits whether or not you play: it never falls back to your screen (under the
  default `all`, a job with no window runs with no console window, `CREATE_NO_WINDOW`, kept watched: a window
  it shows anyway is ended within half a second);
- only `game.heavy_slots` heavy jobs (default 1; 0 = the normal slots) run at once, and a job already running when play starts drops to below-normal CPU and low I/O priority until play ends (`queue list` and the board say `game mode: 1 slot, low priority`);
- every other job runs at below-normal priority, and the queue's jobs together stay within
  `game.memory_share_pct` of physical memory (one job may always run alone, so nothing waits for ever);
- a job that draws (an app drive, an emulator, any window job) waits until play ends wherever it would run, the
  hidden desktop and a virtual display included, since it renders on the GPU the game uses (`waiting: the owner
  is playing`); only a recipe that runs it hidden lets it run. A job that uses the GPU with no window waits too:
  `queue run --gpu`, `--kind gpu`, or words from `game.gpu_commands`;
- the watch trims once on entering game mode only when the user switched it on by hand (`ramwatch game on`)
  since the previous pass and no game on the games list or in a game library, no full-screen app and no
  launcher's running game is seen; never when a running game, a full screen or a load was noticed (that trim
  would empty the game's own memory), and not again (emptying working sets makes a running game stutter), and
  sends no memory alert;
- a pass that cannot read game mode keeps the last reading: the throttle stays, nothing is trimmed and no VM
  cap is lifted until a pass reads it again;
- the processes a running job lowered are remembered with their start time until they are back to normal (a
  failed process list or a refused restore is retried next pass; a child that outlives its job is put back by
  any job's follower or the watch once play is off, by `ramwatch game off`, or by the `queue game-restore`
  helper a job's end starts, so no watch task is needed), a job root pid another program took over is
  recognised by its start time, and the game, everything on the games list and the app in the foreground are
  never lowered. `queue list` and `ramwatch status` name every process still lowered;
- agent sessions' own processes are throttled too, not only the queue's (`game.session_throttle`, on by
  default): language servers, analysis servers, MCP helpers, code generators, compilers and test runners a
  session starts straight. Each watch pass during play finds every process below an agent session (by
  ancestry: a session Claude Code records in `<config>/sessions/`, checked against its start time so a reused
  pid is never taken, plus any process named in `game.session_names`), and puts each at below-normal CPU and
  low I/O priority and off the logical processors left to the game (`game.cores_for_game`: -1, the default,
  leaves a quarter of them, at least 2, the lowest-numbered; 0 changes priority only). Every pass, playing or
  not, remembers which processes were in a session tree, so a helper whose launcher has exited since, or one
  cut off from the session when a process between them ended, is still covered while a session runs. Only a
  launcher some pass saw counts: one that starts a helper and exits between two passes leaves nothing that
  ties the helper to a session (it looks like a program started through a short-lived launcher), so that
  helper is not throttled. A process started during play
  is picked up by the next pass (`ram.watch_minutes` apart; until then a child of a lowered process already
  runs low, since it inherits that); one that inherited the low priority and narrowed cores from a lowered
  parent is recorded with its parent's values (on Windows a child that chose exactly that priority itself
  looks the same, and is put back to normal after). Only a process at normal priority is lowered, so one that
  runs higher or lower by its own choice keeps its priority; its cores are still narrowed. Nothing is stopped
  or suspended. Never touched: the game and everything on the games list; and the app in the foreground and
  any name in `game.throttle_never` (system, audio, input, game launcher and stream host processes by
  default), each with everything it starts, unless a session runs below it: the terminal hosting a session
  may have the focus, and a session may be opened from the desktop shell or started by a service. So a game
  a session started keeps its own processes untouched once it is in front, even if it is not listed. A held
  process that becomes one of these during play (it takes the focus, say) is put back at once. When play
  ends (the pass that reads it off, or `ramwatch game off`), or `game.session_throttle` is turned off, exactly
  what was changed is put back: a process only while it is still the one recorded (same pid and start time),
  its priority only while it is still the one set here, its cores only while they are still the ones set here,
  a refused restore retried next pass. `ramwatch status` says `session throttle: N agent-session processes at
  low priority; K of M cores left to the game, N processes kept off them`, and how many session processes
  could not be changed (access denied, such as an elevated one) and how many calls failed with an error;
- virtual machines are load too. A VM's work is not in the process list, so the watch reads the hypervisor's own
  counters each pass (`ram.vm_cpu`; on Windows the Hyper-V Hypervisor logical-processor total and each virtual
  processor's run time, one short `typeperf` read, never per-thread counters or a process's module list) and
  shows `VM CPU: <vm> 42% of the host` in `ramwatch status` and in `watch.jsonl`. Where the counters do not exist
  (Linux, macOS, no Hyper-V role) it says `not measured`, never 0. When play is on and a VM uses more than
  `game.vm_cpu_pct` of the host, that is a finding naming the VM, and if `game.vm_throttle_command` is set it
  runs once for that VM (`{vm}` is its name, put into the command's words with no shell: use it as a whole
  argument of a program, never inside a script string such as `-Command "... '{vm}'"`; a failed cap is not
  retried in the same play session and stays in the status; with no `game.vm_undo_command` no cap is applied).
  When play ends (the same reading, linger included, that puts the queue's jobs back to normal) the pass runs
  `game.vm_undo_command` (the current setting; the command stored with the cap only when the setting is empty)
  for every capped VM; a failed undo is tried again each pass, and until the cap is
  lifted `ramwatch status` and `queue list` name the VM. `gnomonkit ramwatch game vm-release` lifts the caps at
  once. When `game.vm_undo_command` differs from the undo stored with a cap and succeeds, the cap stays listed
  (`VM cap to CHECK`) and no pass runs an undo for it: check the VM, run the stored undo only if it is still
  capped, then
  `gnomonkit ramwatch game vm-release --lifted <vm>` (which clears only a record marked to check). Every cap
  and undo result is logged to `game-vm.jsonl`. The counter read (10 s) and every cap or undo
  command (30 s) are killed past their limit and read as not measured or a failed command; one pass's commands
  share a 90 s budget, the rest waiting for the next pass; a lock keeps a pass and a release from running at
  once.

When play ends, the held jobs start in their turn order. For `game.report_hours` after, the board and
`dispatch.py list` say which held jobs started and how long each waited.

**Recipes: how a project's window job runs hidden.** A project commits `.claude/gnomonkit-hidden-runs.json`:

```json
{"recipes": [
  {"match": "example-tool drive", "hidden": "example-tool drive --headless"},
  {"match": "example-app.exe", "start": "minimized"}
]}
```

`hidden` replaces the matched words with a command that shows no window; `start: minimized` starts the process
minimized without taking focus. A recipe's `match` also marks the command as window-showing, so a recipe with
only a `match` adds a launch the table does not know. On the hidden desktop a job runs its own command; the
recipe is used where there is no hidden desktop.

**The guard.** While game mode is on, and on Windows at any time while the hidden desktop is in use, the
game-mode window guard (block `game_mode`) refuses a window-showing shell command started outside the queue and
names the route: `gnomonkit queue run --window -- <command>`, which runs it on the hidden desktop (or, where
there is none, waits for the end of play). Set it to keep, warn or off on the board (Switches: guard switches);
`GNOMONKIT_GAME_GUARD=off` also turns it off.

**Which way failures fall.** Everything fails towards "not playing": a probe that cannot tell, an unreadable
setting or state, or an error in the guard lets the command or job through. A wrong refusal would stop a
session's work; a missed one costs one window. Off Windows the full-screen and launcher probes report nothing,
and the hand switch and games list still work.

## Language servers: one per worktree you are working in

An editor window opened on a worktree starts its own analysis server for each language in it (Dart's
analysis server, a TypeScript server, Pylance or pyright, and so on), and a session with a
language-server plugin can start one too. Ten worktree windows mean ten analysis servers, each
holding that worktree's whole index.

- **Open a worktree in an editor window only while you work in it**, and close the window when you
  are done. Sessions do not need an editor window on their worktree.
- **Prefer one window with several folders over one window per worktree** when you do need several:
  some language extensions share one server across a window's folders.
- **Limit analysis to open files where the extension allows it.** Examples in VS Code: the Dart
  extension's `dart.onlyAnalyzeProjectsWithOpenFiles`, Pylance's `python.analysis.diagnosticMode`
  set to `openFilesOnly`, and `typescript.tsserver.maxTsServerMemory` to cap the TypeScript server.
  Set them in the user settings so every window gets them.
- **Removing a worktree does not stop its servers.** `dispatch.py close` and `sweep` name every
  editor window and language server still running for a worktree they remove (or would remove, in a
  dry run), with its pid and the command that stops it. They never stop one themselves: close the
  editor window, which ends its servers cleanly. On Windows a server holding a file in the worktree
  makes the move to the holding area fail; the result says so, and the next sweep moves it once the
  window is closed.

## MCP servers: one shared copy instead of one per session

A stdio MCP server runs as a child of every session that has it configured, so N sessions run N
copies. For a server that keeps no per-session state, `gnomonkit mcp` runs one copy per machine:

1. List it in `~/.gnomonkit/mcp.toml` (`GNOMONKIT_HOME`), with the command that starts it:

   ```toml
   [servers.docs-search]
   command = ["python", "-m", "docs_search_server"]
   ```

2. Point the session's MCP config at the relay instead of the server, in the plugin's, overlay's or
   project's `.mcp.json`:

   ```json
   {"mcpServers": {"docs-search": {"command": "gnomonkit", "args": ["mcp", "relay", "docs-search"]}}}
   ```

   That form needs the launcher's folder on PATH (`gnomonkit install-launcher`). For a server registered
   at user scope, `gnomonkit mcp config docs-search` prints the `claude mcp add` line that runs the
   relay through the launcher by full path, which keeps working after the plugin updates.

3. Nothing else is needed: the first session's relay starts the shared copy. To have it up before
   any session needs it, register it to start at login: `gnomonkit mcp login-task docs-search`
   (Windows; run it yourself in a terminal).

### How the one shared copy stays the only copy

- **The relay starts it.** When no shared copy answers, the relay starts `gnomonkit mcp serve NAME`
  itself, detached from the session so it outlives it, and connects to it. A lock file next to the
  record (`~/.gnomonkit/mcp/NAME.start`) lets only one relay start it; the others wait for that one.
  A relay waits up to 15 seconds (`GNOMONKIT_MCP_START_WAIT`, in seconds) so the session's MCP
  connection does not time out. If the shared copy fails to start, or is not up in time, the relay
  runs a private copy for that session and writes the reason to the log.
  `GNOMONKIT_MCP_AUTOSTART=off` turns the start off; relays then use a shared copy only when one is
  already up.
- **It restarts its server.** `mcp serve` restarts the server when it exits, after a pause that grows
  with each failure in a row (1 second up to a minute). After six failed starts in a row (a server
  that dies within a minute of starting counts as a failed start), it gives up and exits 1. The next
  relay that needs it starts it again. Requests sent while the server restarts wait for it (up to
  90 seconds). The HTTP port and token stay the same, so connected sessions notice nothing but the
  wait.
- **Every start and exit is logged**, in `~/.gnomonkit/mcp/NAME.log`, with the exit code and the
  server's last lines of error output. Relays that fall back to a private copy or move off one are
  logged there too. `gnomonkit mcp status` prints the last three lines.
- **The login task does not stop it, and brings it back.** `login-task` registers the task with no
  run-time limit (a task made the plain way is stopped after 72 hours), set to keep running on
  battery, and to run again every 5 minutes after login. Task Scheduler's restart-on-failure does not
  fire when the program exits with an error, so restarting the server is `mcp serve`'s job, and the
  5-minute repeat starts `mcp serve` again if it gave up or was stopped. While it runs, the repeat
  is ignored; a run that finds a shared copy already up (one a relay started) exits 0 and leaves it
  alone. A task registered before this change keeps the old limits until you run `login-task` again.
- **A private copy moves to the shared copy without a restart.** The relay sits between the session
  and the server, which talk over its own stdin and stdout. A relay running a private copy checks for
  a shared copy every 5 seconds and on each request, and tries to start one itself every 5 minutes.
  Once one answers, the relay opens the session on it with the client's original `initialize`, sends
  every new request there, lets the private copy finish the requests it already has, then stops it.
  The session sees one unbroken MCP connection and nothing to reconnect. A relay already on the
  shared copy that loses it starts a new one (or finds the one another relay started), reopens its
  session there and sends the request again.
- **Relays from before core 1.54.0 cannot move.** They passed the session's own stdin and stdout
  straight to the server, so nothing sat between them that could change where requests go. Such a
  session keeps its private copy until it restarts, or until you reconnect the server from `/mcp` in
  that session, which starts a new relay.
- **`gnomonkit ram --clean` leaves the shared copy alone**, though the relay that started it is gone.

To find the servers worth sharing, `gnomonkit mcp status --candidates` lists every stdio MCP server
command running more than once, with how many copies, their memory (with what each copy started) and
whether `mcp.toml` lists it; `gnomonkit ram` sums them in one line. A listed one that still runs
several copies has a config that starts it directly.

`gnomonkit mcp status` shows, for each server in `mcp.toml`:

- whether the shared copy is up, its memory and how many sessions use it;
- how many sessions run a private copy and their total memory;
- how many copies a config starts directly, bypassing the relay (point that config at the relay);
- the last lines of the server's log.

Each copy's memory is its whole process tree: the server's launcher, the interpreter the launcher
starts, and any workers. The launcher on its own is a small part of that. `--json` gives the same as
fields (`shared_bytes`, `sessions`, `private`, `private_bytes`, `direct`, `direct_bytes`, `events`).

The shared copy listens on 127.0.0.1 only and needs the token in `~/.gnomonkit/mcp/<name>.json`. Share
only servers that keep no per-session state: no per-session login or subscriptions, and no questions
back to the client (sampling, elicitation, roots), which the shared copy does not pass on.

### The caller's folder and session id

One shared process answers every session, so its own working folder and environment say nothing about
who is asking. The relay therefore adds the calling session's details to every request it passes on
(each message with a `method` and an `id`; notifications and answers go through unchanged), in
`params._meta`:

| Key | Value |
| --- | --- |
| `gnomonkit/cwd` | the session's working folder, as an absolute path (the folder the session started the relay in) |
| `gnomonkit/session` | the session id, from `CLAUDE_CODE_SESSION_ID` (or `CLAUDE_SESSION_ID`); left out when the session's environment has neither |

The relay sets both itself and replaces any value the client sent under those keys; other `_meta`
entries (a `progressToken`, say) are kept. A request's `params` must be an object for this; one with
positional params goes through unchanged.

When no shared copy runs, the relay starts the server for that session instead, and the same values
arrive in that process's environment as `GNOMONKIT_CWD` and `GNOMONKIT_SESSION` (the latter only when
there is a session id). A server that should work both ways reads them in this order:

```python
def caller(params: dict) -> tuple[str, str]:
    meta = params.get("_meta") or {}
    cwd = meta.get("gnomonkit/cwd") or os.environ.get("GNOMONKIT_CWD") or os.getcwd()
    session = meta.get("gnomonkit/session") or os.environ.get("GNOMONKIT_SESSION") or ""
    return cwd, session
```

These names are stable: a server can depend on them. With them a server that keys on the caller's
folder or session (ranking results for the repo you are in, a log per session) can be shared too. It
must still keep nothing between calls that belongs to one session unless it keys that state on these
values. They are what the session reports, not a proof of identity: every session on the machine
reaches the same server with the same token, so do not use them to keep one session's data from another.

## Browser automation: on only in the projects that use it

A browser automation plugin (Playwright's, for one) starts a browser for each session that has it, and
one session's browser cannot be shared with another. With the plugin on user-wide, every session pays
for it, and two sessions that both use it can fight over the same browser profile. Keep it off
everywhere and switch it on per project:

1. Off user-wide, once, in a terminal:

   ```
   claude plugin disable playwright@claude-plugins-official --scope user
   ```

2. On in a project that needs a browser, from that project's folder:

   ```
   claude plugin enable playwright@claude-plugins-official --scope local
   ```

   Local scope writes the project's `.claude/settings.local.json`, which git does not track, so the
   tracked `.claude/settings.json` and every other project stay as they are. In a session already
   running, type it as `! claude plugin enable ... --scope local` and then run `/reload-plugins`. A git
   worktree is a folder of its own: it needs the same line if a session there uses the browser.

Do not switch it on at project scope (that edits the tracked settings for everyone who clones the
project) and do not uninstall it per project: an uninstall at project scope rewrites the tracked
`settings.json`.

You do not have to remember step 2. When a prompt reads like a browser task (open or visit a page,
click or fill something on it, take a screenshot of it, check how it renders) and the plugin is
installed but off for this project, core's `browser_nudge` hook gives the session that exact line to
hand you, once per session; the session does not run it itself. Code about browsers ("add a Playwright
test") does not need the plugin and stays quiet. For another browser plugin, list it in the
`browser.plugins` setting: `gnomonkit profile set browser.plugins=name@marketplace`.
`GNOMONKIT_BROWSER_NUDGE=off` turns the hook off.
