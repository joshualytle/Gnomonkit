"""The heavy-job queue as dispatch sees it: the brief section every session gets, and the lines `list` prints.

The queue itself is core's `gnomonkit queue` (gnomonkit_cmds/jobqueue.py): heavy jobs (test suites, builds,
emulators, integration drives) wait for a turn instead of starting at the same time, and nothing is ever stopped.
Dispatch only tells each session to use it and shows what runs and waits, reading core's state file
(~/.gnomonkit/queue/state.json, GNOMONKIT_HOME moves it) without its lock: a read that races a write shows nothing
for one listing. Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

QUEUE_NOTE = """
## Heavy jobs

Sessions on this machine take turns for heavy jobs: test suites, builds, emulators and integration drives. Run
each through the queue, never straight:

    {gk} queue run --kind test -- <command>

`--kind` is test, build, emulator or drive (each has a usual memory size, a setting), or give the size with
`--est 5G`. The job starts at once when the machine has room; otherwise it waits in line, prints its place and
what is ahead, and starts when its turn comes. The exit code is the command's. The queue never stops a job;
don't stop other sessions' jobs to make room, and don't start a second heavy job of your own while one runs. A
wait can outlast a shell call's timeout: run a long or queued job in the background. `{gk} queue list` shows
what runs and waits. To wait for a job you did not start in the background yourself, run `{gk} wait-job <id>`
in the background: it prints the exit code and the last useful lines once, when the job ends; never sleep and
read its log or `queue list` again and again. If a job is stopped part way anyway (low memory, a crash), run it
again once there is room: `{gk} queue rerun <id>` puts it back in line. A job stopped or held for low
memory is reported to your orchestrator, so message it and carry on instead of waiting on the owner: the queue's
notice names it with the `say` or SendMessage command, and a project with none says so.
A job using one shared resource (a fixed port, one emulator) names it, `--needs port:9999`; two never run together.

Nothing you start may open a window on the user's screen or take its focus. A job that shows one (an app run or
drive, a game-engine run, an emulator, a desktop app, a headed browser) goes through the queue with `--window`
(drive and emulator kinds and known launches count already). On Windows the queue runs jobs on the agents'
hidden desktop, where their windows never reach the screen, even while the user plays; if that desktop cannot
be used, a window job waits rather than start on the screen. A link or document opened in a program already
running (`start https://...`) cannot be hidden: it opens on the user's screen (a `--screen` job). `{gk} queue desktop status` lists
what runs there, `{gk} queue desktop capture` saves pictures of its windows (a GPU-drawn window may come out black: use the app's
own screenshot route), `{gk} queue desktop dismiss` closes them. Elsewhere, while the user plays (game mode: `{gk}
ramwatch status`), a window job waits until play ends or runs by the project's .claude/gnomonkit-hidden-runs.json
recipe; Linux uses a virtual display when xvfb-run is installed. Started any other way, such a command is
refused. The command sees GNOMONKIT_QUEUE_WINDOW=1. Prefer a hidden flag (`--headless`) where the tool has one.
"""


def gk_command(script) -> str:
    """How a brief writes core's command: the interpreter and gnomonkit.py's path, or `gnomonkit`."""
    return f'"{sys.executable}" "{script}"' if script else "gnomonkit"


def queue_note(script) -> str:
    return QUEUE_NOTE.format(gk=gk_command(script))


def state_path() -> Path:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    home = Path(os.path.expanduser(raw)).resolve() if raw else Path.home() / ".gnomonkit"
    return home / "queue" / "state.json"


def load() -> dict:
    """{"running": [jobs], "waiting": [jobs in turn order]}; empty when there is no queue or it can't be read."""
    try:
        d = json.loads(state_path().read_text(encoding="utf-8"))
        jobs = [j for j in d.get("jobs") or [] if isinstance(j, dict)]
    except (OSError, ValueError, AttributeError):
        return {"running": [], "waiting": []}
    wait = sorted((j for j in jobs if j.get("state") == "waiting"),
                  key=lambda j: (-int(j.get("priority") or 0), -float(j.get("share") or 0), j.get("seq") or 0))
    return {"running": [j for j in jobs if j.get("state") == "running"], "waiting": wait}


def _job(j: dict) -> str:
    size = (j.get("est") or 0) / 1024 ** 3
    return f"#{j.get('id')} {j.get('label') or 'job'} ({size:.1f} GB, {os.path.basename(str(j.get('cwd') or ''))})"


DONE_OUTCOMES = ("ok", "released")    # as core: every other outcome may run again
RERUN_SHOW_S = 86400        # core's `queue list` names a stopped or failed job for a day too
USAGE_STOP = "usage"        # core's stop_reason for a job whose session was stopped for plan usage


def _usage_hold(cwd) -> str:
    """Why a usage stop still holds for `cwd` ("" when none does): core's own rule (gk_usage.usage_stop_holds),
    the one `queue rerun` refuses by, so the board never offers what core would refuse or the other way round.
    Raises when core cannot be found."""
    from interjector import ownerq as OQ
    script = OQ.core_script()
    if script is None:
        raise RuntimeError("Gnomonkit core was not found")
    hooks = str(Path(script).parent / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import gk_usage
    return gk_usage.usage_stop_holds(str(cwd or ""))


def rerun_report(now: float | None = None, log=None, snap=None, hold=None) -> list:
    """The failed and stopped jobs of the last day that may go back in line, newest first, for the board's
    `rerun` action: [{"id", "label", "kind", "project", "outcome", "rc", "ended", "rerun", "why"}]. "rerun" is
    False with "why" for one stopped with its session for plan usage while that stop holds. A job run again since
    (a later entry or a queued job with the same command and folder) is left out. Core checks it all again."""
    now = time.time() if now is None else now
    log = _log(state_path().parent / "log.jsonl") if log is None else log
    snap = load() if snap is None else snap
    queued = [(j.get("cmd"), j.get("cwd")) for j in snap["running"] + snap["waiting"]]
    queued_of = {j.get("rerun_of") for j in snap["running"] + snap["waiting"]}
    out = []
    for i, e in enumerate(log):
        try:
            ended = float(e.get("ended") or 0)
        except (TypeError, ValueError):
            continue
        if not e.get("outcome") or e.get("outcome") in DONE_OUTCOMES or not e.get("cmd") or now - ended >= RERUN_SHOW_S:
            continue
        same = (e.get("cmd"), e.get("cwd"))
        if any((x.get("cmd"), x.get("cwd")) == same for x in log[i + 1:]) or same in queued or e.get("id") in queued_of:
            continue
        why = ""
        if e.get("stop_reason") == USAGE_STOP:
            try:
                held = (hold or _usage_hold)(e.get("cwd"))
                why = ("stopped for plan usage; the stop still holds (" + held + ")") if held else ""
            except Exception as ex:  # noqa: BLE001 - as core: a hold that cannot be checked is not offered
                why = "stopped for plan usage; the stop could not be checked (%s)" % ex.__class__.__name__
        out.append({"id": e.get("id"), "label": e.get("label") or "job", "kind": e.get("kind"),
                    "project": os.path.basename(str(e.get("cwd") or "").rstrip("/\\")), "outcome": e.get("outcome"),
                    "rc": e.get("rc"), "ended": ended, "rerun": not why, "why": why})
    out.sort(key=lambda r: -r["ended"])
    return out[:10]


def ended_jobs(since: float, until: float, log=None) -> list:
    """The jobs core logged as ended in (since, until] that a session queued, oldest first: what the start pass's
    job-finished event reads. A job cancelled while it waited (`cancelled (stop)`) never ran and is left out, and so
    is one its own session ended (`stop_reason: "owner"`): that session knows, there is nothing to tell it."""
    log = _log(state_path().parent / "log.jsonl") if log is None else log
    out = []
    for e in log:
        try:
            ended = float(e.get("ended") or 0)
        except (TypeError, ValueError):
            continue
        if not e.get("session") or not since < ended <= until or str(e.get("outcome") or "").startswith("cancelled") \
                or e.get("stop_reason") == "owner":
            continue
        out.append(dict(e, ended=ended))
    out.sort(key=lambda e: e["ended"])
    return out


def game_state_path() -> Path:
    return state_path().parent.parent / "ram" / "game-state.json"


def _read_json(path: Path):
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _log(path: Path) -> list:
    try:
        rows = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in rows:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def game_report(now: float | None = None, rec=None, snap=None, log=None) -> dict:
    """Game mode as the board and `list` show it: {"on", "source", "since", "ended", "held": [waiting window
    jobs], "started": [held jobs that started after waiting for play, newest last]}. "started" covers the last
    `game.report_hours` (core writes the window into game-state.json). {} with no game state."""
    now = time.time() if now is None else now
    rec = _read_json(game_state_path()) if rec is None else rec
    snap = load() if snap is None else snap
    if not isinstance(rec, dict):
        rec = {}
    held = [j for j in snap["waiting"] if j.get("game_held")]
    try:
        window = float(rec.get("report") or 4 * 3600)
    except (TypeError, ValueError):
        window = 4 * 3600.0
    log = _log(state_path().parent / "log.jsonl") if log is None else log
    started = []
    for j in list(log) + list(snap["running"]):
        try:
            when = float(j.get("started") or 0)
        except (TypeError, ValueError):
            continue
        if j.get("game_waited") and now - when <= window:
            started.append(j)
    started.sort(key=lambda j: float(j.get("started") or 0))
    if not rec and not held and not started:
        return {}
    return {"on": bool(rec.get("on")), "source": rec.get("source") or "", "since": rec.get("since"),
            "heavy_slots": rec.get("heavy_slots"),
            "ended": rec.get("ended"), "held": held, "started": started}


def _mins(seconds) -> str:
    try:
        return "%d min" % (float(seconds) // 60)
    except (TypeError, ValueError):
        return "?"


def game_lines(now: float | None = None, report=None) -> list:
    """While game mode is on: its source and the window jobs it holds. After it ends (for `game.report_hours`):
    which held jobs started and how long each waited. [] otherwise."""
    now = time.time() if now is None else now
    g = game_report(now) if report is None else report
    if not g:
        return []
    out = []
    if g["on"]:
        line = f"game mode: on ({g['source'] or 'on'})"
        if g.get("since"):
            line += f" for {_mins(now - float(g['since']))}"
        if g.get("heavy_slots") is not None:
            slots = int(g["heavy_slots"] or 0)
            line += "; heavy jobs: %s, low priority" % ("%d slot%s" % (slots, "" if slots == 1 else "s") if slots
                                                        else "normal slots")
        line += ("; window jobs held until play ends: " + "; ".join(_job(j) for j in g["held"])
                 if g["held"] else "; no window job held")
        out.append(line)
    elif g["held"]:
        out.append("game mode: off; held window jobs start in turn: " + "; ".join(_job(j) for j in g["held"]))
    if not g["on"] and g["started"]:
        ago = f" {_mins(now - float(g['ended']))} ago" if g.get("ended") else ""
        out.append(f"game mode ended{ago}; held jobs that started: " + "; ".join(
            f"{_job(j)} after {_mins(j.get('game_waited'))}" for j in g["started"]))
    return out


def pressure_path() -> Path:
    return state_path().parent.parent / "ram" / "pressure.json"


def memory_lines(now: float | None = None, rec=None) -> list:
    """One line when core's memory watch (`gnomonkit ramwatch`) last read memory over a threshold or holds heavy
    jobs; a line saying the watch stopped when its reading is stale; [] otherwise (or with no watch)."""
    if rec is None:
        try:
            rec = json.loads(pressure_path().read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return []
    if not isinstance(rec, dict):
        return []
    now = time.time() if now is None else now
    try:
        age = now - float(rec.get("time") or 0)
        stale = age > float(rec.get("stale_after") or 900)
    except (TypeError, ValueError):
        return []
    if stale:
        return [f"memory watch: last reading {int(age // 60)} min ago, so it is not running "
                "(`gnomonkit ramwatch status`)"] if age < 7 * 86400 else []
    g = rec.get("growth")
    grow = [str(g["line"])] if isinstance(g, dict) and g.get("line") else []
    if not rec.get("hold") and not rec.get("over"):
        # below every line: the board still says so when something climbs past the watch's growth line
        return grow if grow and g.get("alert") else []
    r = rec.get("reading") or {}
    parts = []
    if r.get("used_pct") is not None:
        parts.append(f"physical {r['used_pct']:.0f}% in use")
    if r.get("commit_pct") is not None:
        parts.append(f"commit {r['commit_pct']:.0f}% ({(r.get('commit_free') or 0) / 1024 ** 3:.1f} GB free)")
    why = rec.get("hold_why") or "; ".join(rec.get("over") or [])
    out = ["memory: " + ", ".join(parts) + (f"; heavy jobs hold: {why}" if rec.get("hold") else "")]
    # the watch's own explanation (recorded by core's `ramwatch tick`): the biggest groups, one line
    w = rec.get("why")
    if isinstance(w, dict) and w.get("groups"):
        out.append("memory cause: " + ", ".join(
            f"{g.get('name')} ({g.get('kind')}) x{g.get('count')} {(g.get('private') or 0) / 1024 ** 3:.1f} GB"
            for g in w["groups"][:3]) + ("; `gnomonkit ramwatch status` has the rest" if w.get("unaccounted") else ""))
    return out + grow


def text_lines(snap: dict | None = None, now: float | None = None) -> list:
    """One line for what runs and one for what waits; [] for an empty queue."""
    snap = load() if snap is None else snap
    now = time.time() if now is None else now
    out = []
    if snap["running"]:
        out.append("heavy jobs running: " + "; ".join(
            f"{_job(j)} {int((now - (now if j.get('started') is None else j['started'])) // 60)}m" for j in snap["running"]))
    if snap["waiting"]:
        out.append("heavy jobs waiting, in turn order: " + "; ".join(_job(j) for j in snap["waiting"]))
    return out
