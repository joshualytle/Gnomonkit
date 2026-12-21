# The heavy-job queue

`gnomonkit queue` makes heavy jobs (test suites, builds, emulators, integration drives) from many sessions
take turns instead of starting together and running short of memory. Work may pile up, and it works
through. The queue never stops a job by itself; `queue cancel` ends one on a session's own say-so.

## Using it

```sh
gnomonkit queue run --kind test -- pytest -q
gnomonkit queue run --est 6G --label "release build" -- ./gradlew assembleRelease
```

`--kind` picks a usual memory size from the `queue.estimates` setting (test, build, emulator, drive, agent,
light); `--est` gives one yourself. The job starts at once when there is room; otherwise it prints its place in
line and what is ahead, and starts when its turn comes. The exit code is the command's. A single argument after
`--` is run as a shell command line; several are run as they are.

`--needs TAG` (repeatable) names a shared resource the job uses beyond memory: a fixed local port, one emulator,
one device, one desktop app instance, such as `--needs port:9999` or `--needs emulator`. A tag is an opaque string.
See "Shared resources" below.

| Command | What it does |
|---|---|
| `queue run ... [--needs TAG] -- COMMAND` | wait for a turn, run, always give the turn back |
| `queue acquire ... [--pid N] [--no-wait]` | wait for a turn and hold it; prints its id. Without `--pid` the turn is a lease of `queue.lease_minutes` |
| `queue release ID [--rc N]` | give a held turn back |
| `queue list [--json]` | what runs, what waits in turn order, and jobs stopped or failed in the last day. A waiting job held by a tag says which tag and which running job holds it (`--json`: `held_by`, a list of `{tag, id, label}`). `--json` adds `machine`: `free` and `floor` in bytes (`free` is null when unknown), `heavy_slots` (0 = unlimited) and `heavy_in_use` |
| `queue cancel ID` | end one job's process tree and log it, for a job of your own project only: the session that queued it, its parent, or the project's primary once the queuing session has ended. `queue list` marks a running job whose session ended as ORPHANED with its age |
| `queue priority ID N` | move a waiting job up (higher first) or down |
| `wait-job [ID] [--log FILE]` | wait for a job to finish, then print its exit code and the last useful lines of its output once; a test job's last 40 output lines are kept in its log entry (`queue/log.jsonl`, local to this machine) for it ([WAITING.md](WAITING.md)) |
| `queue rerun ID [--detach]` | run a logged failed or stopped job's command again, in its folder, through the queue (`--detach`: from a background child, returning at once) |
| `queue desktop [status\|dismiss\|capture\|show\|reset]` | the agents' hidden desktop, where queued jobs open their windows ([below](#windows-the-agents-open-the-hidden-desktop)) |

Sessions that dispatch starts are told to use it in their brief, and `dispatch.py list` shows the queue.

## When a job may start

1. **Its turn.** Waiting jobs are ordered by `--priority`, then by their project's tier, then first come. Only the
   first in line may start, so a big job is never passed over for ever. A job held by its project's cap, by a
   `--needs` tag a running job holds, or for game mode steps aside, so the jobs behind it may start; a job behind
   it that wants one of its tags still waits.
2. **A heavy slot.** Fewer than `queue.heavy_slots` heavy jobs run. A `--light` job does not take a slot.
3. **Its shared resources.** No running job holds a tag it names with `--needs` (see below).
4. **Memory.** Free memory, less the estimates of jobs that started in the last `queue.settle_seconds` (they have
   not allocated yet), less `dispatch.start_reserve_gb` (1) for each session dispatch started in the last
   `dispatch.start_burst_minutes` (10) (a new session's runtime and servers are still growing; a light job
   skips this), less this job's estimate, stays at or above the floor: `queue.floor_gb`, or
   `ram.commit_floor_gb` when that is not set. On Windows free memory is the smaller of free RAM and free commit.
   When nothing from the queue runs and the first job has waited `queue.alone_after_minutes`, it starts once
   free memory is at the floor, its estimate aside, so the queue never waits for ever on memory something else
   holds.
5. **Plan usage (agent work only).** A job marked `--usage` or `--kind agent` waits while any plan limit window
   reads at or above `queue.plan_ceiling_pct`. The reading is the plan meter file `gnomonkit usage` reads
   ([LIMIT-METER.md](LIMIT-METER.md)); with no reading there is no wait, never a guess.

## Tiers: which project goes first

A project's tier is its share in the usage allocation, set by you with `gnomonkit usage allow FOLDER PERCENT`
(agents cannot change it). A job from a project with a bigger share goes ahead of one with a smaller share. The
project with the top share may fill every heavy slot; one with a smaller share may hold its proportion of them,
at least one. A job held only by its own project's limit steps aside for the jobs behind it. A job that has
waited `queue.max_wait_minutes` ranks with the top tier, so lower tiers still work through. With no shares set
the queue is plain first come.

## Shared resources (`--needs`)

Memory and slots are not the only things two jobs can collide on. Two jobs that fit in memory can still both
want one fixed local port, one emulator, one device or one desktop app instance: both start, and one fails or
measures nothing. Name such a resource with `--needs TAG` (repeatable; on `run` and `acquire`):

```sh
gnomonkit queue run --kind drive --needs port:9999 -- <drive command>
gnomonkit queue run --kind emulator --needs emulator -- <emulator command>
```

- A job does not start while a running job holds a tag it names. Its wait message and `queue list` name the tag
  and the holder (`needs port:9999, held by #12 drive (...)`); the holder's row says what it holds.
- Jobs with no tag in common are unaffected. A tag-blocked job steps aside like one held by its project's cap,
  so jobs behind it with another tag or none start when a slot and memory allow.
- It is not starved: a later job never takes a tag that a job ahead of it in line also wants, even when that job
  waits for another of its tags, so a job naming two tags is not passed for ever by jobs naming one of them.
  Once its tags are free it is back in its place.
- Case is folded and runs of spaces become one, so `Port:9999` and `port:9999` are one tag. A tag is at most 80
  characters; an empty one, or one with a newline, tab or other control character, is refused.
- A holder that is lost or whose lease runs out frees its tags with its slot (the same rule). A job record from
  before tags holds none. A rerun keeps the job's tags.
- An `acquire` without `--pid` holds its tags only for its lease (`queue.lease_minutes`); if the work runs longer,
  another job can take the tag. For tagged work use `queue run`, or `acquire --pid <the worker's pid>`.
- Do not nest: a command run with `--needs X` that itself runs `queue run --needs X` waits for its own parent
  for ever. Name the tag once, on the outer job.

## Windows the agents open: the hidden desktop

A job that opens a window never shows it on the user's screen. On Windows the queue starts its jobs on a desktop
of their own, `GnomonkitAgents`, a second desktop in the user's window station that is created when a job needs
it and never switched to. A program started there opens its windows there, and so do the programs it starts:
they cannot be seen, take focus or read the user's keyboard and mouse, so they can run at any time, during a
game included.

- **Which jobs.** `queue.hidden_desktop` is `all` (the default: every job; a console job runs there unchanged and
  its output still comes back, and a window nobody expected is kept off the screen too), `window` (only jobs
  classed as showing a window) or `off` (nothing; window jobs follow game mode as before).
  `GNOMONKIT_HIDDEN_DESKTOP=off` turns it off for one process tree. `all` is the only mode with a safety net: under
  `window` a window job the launch table misses runs on the user's screen.
- **GPU jobs.** A job that computes or renders on the GPU with no window (a local model, CUDA work, a hardware
  encode) is marked by `--gpu`, `--kind gpu` or words from `game.gpu_commands` (`*` matches any characters,
  as in `*_nvenc`; a plain word matches the program the job runs, a pattern or a flag its arguments, never a
  path; an entry with no literal character such as `*`, or one that matches ordinary commands such as `-*`,
  is refused; leading `env`, `sudo -u someone`, `nice -n 10`, `npx --yes`, `uv run` and `poetry run` are
  skipped); it waits while the user plays.
- **Window jobs.** A job shows a window when it is started with `--window`, its kind is on `game.window_kinds`,
  its command starts a known launch (the table in `gnomonkit_cmds/_gamemode.py`: a game engine run without its
  no-window flag, `flutter run` or `flutter drive` to a desktop device, browser automation in a headed mode, an
  emulator start, an Electron or Tauri app run), holds words from `game.window_commands`, or the project's recipes
  name it (a recipe with only a `match` adds a launch for that project). Such a job's command sees
  `GNOMONKIT_QUEUE_WINDOW=1` in its environment, wherever it runs, so a project's launcher can tell.
- **`--screen`.** A job that truly needs the user's screen says so: it runs there, never on the hidden desktop,
  and game mode holds it while the user plays.
- **Its process tree.** Each job starts suspended and goes into a job object of its own before it runs, so its
  process tree is exactly that object's members: the watch never mistakes a process ID another program reused for
  the job's, and ending the job ends its tree and nothing else. The tree is ended when the run is interrupted
  (Ctrl-C, a shell call's time limit) or fails, and when the queue process itself dies. A daemon the job leaves
  behind when it exits normally (a build daemon) keeps running, as before. Only the job's standard input, output
  and error are inherited. Note the change: a long build started in a foreground `queue run` now ends when the
  shell call that started it is killed for its time limit; run such jobs in the background.
- **When a job object cannot hold a job.** Whether one can is probed once per process (a command interpreter is
  created suspended, never run, put in a job object and ended), so the route does not read healthy when it is
  not; a job's start that finds it so probes again at once and records it (`"contain": false` in
  `queue/desktop-broken.json`) only when that probe or a second start fails too, so one passing failure (the
  program gone before it was put in its job object) never holds window jobs. A program created suspended for a
  check that cannot be ended (a security product refusing it) is tried again and, if it stays, a line says so. Then a
  job that shows no window runs as before, plain and not contained (the queue cannot track or end its tree, and a
  window it opens is not watched), and its start line and log entry say so; window jobs wait. The queue never
  becomes unable to run console jobs for it. `queue desktop reset` probes again.
- **Verify or hold.** After the start the queue reads the desktop of the job's main thread where it can (a console
  program that never touches the window system has none) and, for the whole run, watches the user's desktop for a
  visible window of the job's process tree (every half second: a window that gets there is ended within half a
  second; the desktop itself is what keeps windows off). If the desktop cannot be created or started on, the job
  does not run on the user's screen: the failure is recorded in `queue/desktop-broken.json`, the job goes back in
  line, and every window job waits (stepping aside, so others still start) with a line naming why, until
  `queue desktop reset`. A failed start counts against the desktop only when the same command starts without it:
  it is tried once more off the desktop, created suspended (none of it runs, so it can show nothing) and ended at
  once. A start that fails that way too (a program or folder that does not exist, a folder given as the program,
  access denied, a command line too long, blocked by policy, low memory) is the job's own failure: it fails with
  127, as before, and nothing is recorded.
- **When the desktop is not available.** Under `all` a job that shows no window still runs, on the user's desktop
  with no console window and its first window hidden (`CREATE_NO_WINDOW`, `SW_HIDE`), in its job object and kept
  watched; its start line and its log entry (`desktop: console`) say so. Those flags do not stop a window: a
  program that shows its own window (most GUI programs) still shows it on the user's screen, where it can take
  focus until the watch ends it within half a second. That is the accepted cost of `all` for a window job the
  launch table missed. A window job waits; only `--screen` runs one on the screen. A job that cannot be started
  even that way is logged as failed, not retried in a loop.
- **An unproven reading.** The thread reading rests on a call (`GetThreadDesktop` on another process's thread)
  that only a live proof on a real Windows desktop confirms (the maintainers run it; it is not shipped). Until
  it has passed, a reading of another
  desktop never ends a job by itself: after three such readings with no window of the job found on the hidden
  desktop, a window job is stopped before it can show anything and waits, any other job keeps running watched,
  and the desktop is recorded as not verified. If a window of the job turns up on the user's screen, the queue
  ends its process tree, logs the job as failed and does not run it again by itself.
- **What it cannot catch.** A command that hands its window to a program already running outside the job (a
  document or link opened in the user's browser, `start https://...`, `explorer`, `xdg-open`) opens on the screen.
  The launch table marks such commands as hand-offs: they run as `--screen` jobs (held during play), never on the
  hidden desktop. A single-instance app that forwards to its running copy cannot be told from its command; give
  the tool a direct, headless route.
- **What the guard reads.** The launch table and the window words are matched against the program each simple
  command starts (after `&&`, `||`, `;`, `|`, runners such as `npx`, `sudo`, `timeout`, `xargs`, `cmd /c`,
  `bash -c`, and inside a PowerShell script block such as `ForEach-Object { ... }`), never against text inside
  quotes, a here-document or a commit message. An information form (`--version`, `--help`, `-list-avds`) is not a
  window launch. A `game.window_commands` entry that is a flag (`--headed`) counts as an argument of its own
  (`--headed=false` does not); any other entry (`Start-Process`, `electron .`, `npm run dev`, `npx playwright
  test`) counts when its words lead the command from the program or from any runner before it (`npx`, `env`,
  `npm run`, a module after `python -m`); and neither counts in a command that only searches, documents or
  prints text (`grep`, `rg`, `git`, `Get-Help`, `Get-Command`, `man`, `echo`, `cat` and the like), so
  `grep -rn Start-Process src` or `git log -S Start-Process` is never refused.
- **Pictures and UI drives.** A drive that runs inside the job (an integration test driver, browser automation,
  an engine's own test runner) works there as it does on the screen. `queue desktop capture` saves a PNG of each
  visible window there (PrintWindow from a thread on that desktop); a window the GPU draws can come out black,
  which the capture line says, and then the app's own snapshot route (most engines and test drivers have one)
  is the one to use. Whether a given engine renders normally on a desktop that is never shown is known only once
  it has been run there (the maintainers' live proof checks a plain window).
- **Other platforms.** On Linux a window job runs under a virtual display (`xvfb-run -a`) when xvfb-run is
  installed. Without it, and on macOS, window jobs follow game mode as before (they wait during play), and the
  queue says so when one starts.

| Command | What it does |
|---|---|
| `queue desktop [status] [--json]` | the hidden desktop's visible windows (process, title), the queue's jobs there and any recorded failure |
| `queue desktop dismiss [--force]` | ask each window there to close; `--force` ends the processes still holding one after a few seconds |
| `queue desktop capture [--out DIR]` | a PNG of each visible window there (default folder `queue/captures`) |
| `queue desktop show --switch [--seconds N]` | put the hidden desktop on the screen for N seconds (3 to 30, default 10), then switch back to the desktop that was on the screen. Never runs without `--switch`, and refused while the user plays (game mode); a helper process switches back by itself if the run is killed. The helper is started through a starter that has exited before the switch (no live parent for a process-tree kill to follow) and leaves the job object the run is in; when that is not allowed or the helper cannot start, the screen is not switched |
| `queue desktop reset` | clear a recorded failure so window jobs try the desktop again |

## Stale turns and stopped jobs

A turn whose process is gone, or whose lease ran out, is taken back, so a crashed job cannot block the line.
Every finished job is logged (`queue/log.jsonl`, one JSON record per line, the last `queue.log_keep`) with its
command, folder, project, priority, weight, exit code and outcome, and when it was asked for, started and ended,
so a dashboard reads wait and run times without parsing text. `queue list` names a job
that failed or was stopped part way in the last day, until the same command is run again; `queue rerun ID` puts
it back in line, with the same command, folder, kind, size and usage flag, so it still waits for the memory floor,
a slot and game mode. A rerun is refused for a job that finished ok, has been run again since or is in line
again, and for one stopped with its session for plan usage (`stop_reason: "usage"` on its log entry) while the
plan's 7-day reading is still at or over the stop line for its project. `queue rerun ID --detach` checks the
same and puts the new job in line under the same lock as the check (so two reruns of one job never both get in), then hands it to a background child with no window and returns at once; the child's output, the command's included, goes to `~/.gnomonkit/queue/reruns/<new id>.log`, named in the reply. That is what
the board's **Run again** button (`POST /api/rerun {"id": N}`, see [WHAT-NEEDS-YOU.md](WHAT-NEEDS-YOU.md)) runs.

## Where it lives

`~/.gnomonkit/queue/` (`GNOMONKIT_HOME` moves it): `state.json`, changed only under an operating-system file
lock that the system releases if its holder dies, and `log.jsonl`. Every number is a setting
([PROFILES.md](PROFILES.md), the `queue.*` rows).
