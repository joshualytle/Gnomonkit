"""`dispatch.py health-check`: a regular look at every session's limits and state, run by a script, not a model.

A handoff budget set too low replaces a primary several times a day; one set too close to the harness's
compaction point lets the session be compacted before it hands off; a sub whose parent is gone runs on with
nobody to report to. None of it shows until somebody asks. This pass looks for it on a schedule, with no model
call, over every session dispatch recorded (roles.json), in every project, in all three session kinds:

- **orchestrator**: a primary that other projects' primaries report to (their record names it as
  orchestrator), or that started sessions in another project, and the primaries before and after it in its
  project (the rule is core's hooks/gk_orchestrator.py, which context_watch and the budget tuner share);
- **primary**: every other primary;
- **sub**: a session started by another one for one task.

Per session it reads the transcript (<Claude config folder>/projects/<slug>/<id>.jsonl): the context at start
(the least of the first three model calls), the growth per prompt (the context before one prompt against the
context before the next, inside one context window), the prompts and hours from start to the handoff budget,
and the compactions. Per project and kind it keeps the medians, the compactions and the replacements in the
last day. All of it is MEASURED from the transcripts; the recommended values are ESTIMATED from it.

The limits in force per project: the handoff budget (env.GNOMONKIT_CONTEXT_BUDGET in the project's
.claude/settings.local.json or settings.json, else the core plugin's context_budget option, else the personal
profile's context.context_budget, else 250k), the orchestrator's budget (env.GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET
there, once the installed context_watch reads it, else the handoff budget), the compaction point (autoCompactWindow there, else
env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE percent of the model's window, else COMPACT_SHARE of it, ESTIMATED), and the
model's window (LARGE_WINDOW when a session's model id carries [1m] or its context ever passed WINDOW, else
WINDOW).

Findings, one per problem, each with the recommended value where there is one:

- budget-too-soon: the median session of a kind reaches the budget in under MIN_PROMPTS prompts;
- window-close: the compaction point sits less than WINDOW_GAP above the budget (or under it);
- start-heavy: the median start load takes more than START_SHARE of the budget;
- compacted-before-handoff: a session compacted with its context past the budget, before any handoff;
- replaced-often: a project's primary was replaced more than dispatch.health_max_replacements times in a day;
- budget-trend: the sessions of a kind, by their start load and growth per prompt, will reach the budget in under
  MIN_PROMPTS prompts, though too few have reached it yet for budget-too-soon (raised before the first forced
  handoff);
- budget-near: a running session within NEAR_SHARE of its budget with under NEAR_PROMPTS prompts to go at its own pace;
- over-budget: a running session OVER_PROMPTS prompts past its budget that has not handed off;
- retired-input: a primary a handoff retired that still receives input;
- orphan-sub: a running sub that never reported done whose parent is retired or gone;
- guard-repeats: one guard rule that refused BLOCK_REPEATS or more calls in the last day (the refusals the guard
  should make, gk_blocks.CORRECT_REFUSALS, are not counted);
- poller-stopped: an orchestrator runs but neither the detached watcher (its heartbeat) nor `dispatch.py poll` has
  run a pass for POLL_STALE_MINUTES; the text says to check the watcher, never to start a poll in the session;
- watch-stopped: an installed limit-resume, usage-watch or watcher timer that has not run for TIMER_STALE_FACTOR
  of its interval;
- watch-lagging: the watcher's beat moves, but findings for the orchestrator have waited over an hour to be told,
  or a check held up three or more passes and is left out for hours (orchwatch.attention);
- judge-rules-only: dispatch.watch_judge is on but the watcher's secretary runs on rules alone (no usable route, or
  no passed trial for it on this machine; interjector/secretary.py), with the reason;
- server-outdated: a long-running server (the board server) that still runs from an older plugin version than
  the one installed, so what an update brought is not live until it is restarted (interjector/servers.py).

The run is kept in $GNOMONKIT_HOME/dispatch/health.json (last run, findings, limits per project, coverage).
`dispatch.py poll` reads that file every poll and runs the pass itself when it is due (every
dispatch.health_every_hours, default 4: six times a day); new findings wake the orchestrator through the
poll's WAKE lines, and a clean run wakes nobody. The pass's own timer (`health-check --install`, registered by
the poll on its first run unless dispatch.health_timer is off) runs it while no poll does, which is how a
stopped poller is found.

Limits are the owner's setting: the pass recommends and never changes one. `health-check --apply ID` is the
orchestrator's act (on the owner's standing order, or after asking once): it writes the finding's recommended
value into the project's .claude/settings.local.json (backed up first; refused when git tracks that file) and
logs the change to $GNOMONKIT_HOME/dispatch/limit-changes.jsonl, which the board shows. `--undo` puts the
previous value back.

The one standing rule the owner can set: dispatch.budget_auto_raise_cap (tokens, default 0 = off). With it set, the
pass applies a budget-too-soon or budget-trend recommendation by itself, raising a project's budget by no more than
the cap allows, at most once a day per project and setting, never into a declined value, each change logged as by
"auto-rule" and undoable. Without it nothing changes by itself.

The start-load review (interjector/startload.py) runs in the same pass: what each project's sessions load at start,
with sizes and proposed trims, kept in health.json under "start_load" and printed by `health-check --start-load`.
Standard library only; nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402
from interjector import routinecron as RC  # noqa: E402

ORCHESTRATOR, PRIMARY, SUB = "orchestrator", "primary", "sub"
KINDS = (ORCHESTRATOR, PRIMARY, SUB)
DEFAULT_BUDGET = 250_000
WINDOW = 200_000              # the model's context window, unless a session shows the large one
LARGE_WINDOW = 1_000_000
COMPACT_SHARE = 0.9           # with no compaction point set, the harness compacts near this share (ESTIMATED)
WINDOW_GAP = 50_000           # the compaction point must sit at least this far above the budget
BUDGET_STEP = 50_000          # recommended budgets are rounded up to this
MIN_PROMPTS = 30              # a median session reaching its budget in fewer prompts reaches it too soon
START_SHARE = 0.4             # a start load above this share of the budget is heavy
OVER_PROMPTS = 5              # prompts past the budget with no handoff
TREND_SESSIONS = 3            # measured sessions of a kind before their projected pace is trusted
NEAR_SHARE = 0.8              # a running session this far into its budget is near it
NEAR_PROMPTS = 10             # ... and has fewer than this many prompts to go at its own pace
AUTO_COOLDOWN_S = 24 * 3600    # the auto-raise rule changes one project's one setting at most once in this long
AUTO_KINDS = ("budget-too-soon", "budget-trend")
BLOCK_REPEATS = 3             # one guard rule refusing this many calls in a day
FORMAT_GUARDS = ("heredoc",)  # guards that enforce a way of writing a command, not a limit on what may be done
POLL_STALE_MINUTES = 30
TIMER_STALE_FACTOR = 3
DAY_S = 24 * 3600
BASE_TURNS = 3
MAX_TRANSCRIPT_BYTES = 64 * 1024 * 1024
MAX_SETTINGS_BYTES = 1_000_000
CHANGES_SHOWN = 10
BUDGET_KEY, ORCH_KEY, COMPACT_KEY = "GNOMONKIT_CONTEXT_BUDGET", "GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET", "autoCompactWindow"
PCT_KEY = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"
SETTINGS = ("settings.local.json", "settings.json")

TASK_NAME = "Gnomonkit Dispatch Health Check"
UNIT_NAME = "gnomonkit-dispatch-health-check"
PLIST_LABEL = "gnomonkit.dispatch-health-check"
TIMER_MINUTES = 60           # the timer looks hourly; the pass itself runs only when due
# What `health-check --install` registers, on limit-resume's timer code (limitresume.TIMER's shape).
TIMER = {"command": "health-check", "task": TASK_NAME, "unit": UNIT_NAME, "label": PLIST_LABEL,
         "launcher": "health_check_timer.py", "log": "health-check.log",
         "doc": "check every session's limits and state when the health check is due",
         "description": "Checks every dispatched session's context limits and health when the check is due, "
                        "and records the findings for the orchestrator's poll.",
         "service": "Check every dispatched session's limits and health",
         "timer": "Run the session health check when it is due"}


# ---- paths and small readers ----------------------------------------------------------------------------------
def dispatch_dir() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch"


def state_path() -> Path:
    return dispatch_dir() / "health.json"


def changes_path() -> Path:
    return dispatch_dir() / "limit-changes.jsonl"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    p = state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def _json(path: Path) -> dict:
    try:
        if path.stat().st_size > MAX_SETTINGS_BYTES:
            return {}
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _tokens(v) -> int | None:
    """A token count from a setting: a positive whole number (text or number), else None."""
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return int(n) if n == n and 0 < n < 100_000_000 else None


def _median(xs):
    return int(statistics.median(xs)) if xs else None


def _p90(xs):
    if not xs:
        return None
    s = sorted(xs)
    return int(s[min(len(s) - 1, int(round(0.9 * (len(s) - 1))))])


def _k(n) -> str:
    return "%dk" % round(n / 1000) if isinstance(n, (int, float)) else "?"


def _round_up(n: float, step: int = BUDGET_STEP) -> int:
    return int(-(-int(n) // step) * step)


def project_name(folder) -> str:
    from interjector import poll as TK
    return TK._project({"project": str(folder or "")}) or "unknown"


# ---- limits in force ------------------------------------------------------------------------------------------
def global_budget() -> tuple:
    """(the budget every project without its own runs with, where it came from)."""
    for name in ("CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET", "GNOMONKIT_CONTEXT_BUDGET"):
        v = _tokens(os.environ.get(name))
        if v:
            return v, "plugin option" if name.startswith("CLAUDE") else "environment"
    try:
        import gk_prefs as P
        v = _tokens(P.Reader().get("context.context_budget").value)
        if v:
            return v, "profile"
    except Exception:  # noqa: BLE001 - the profile is optional
        pass
    return DEFAULT_BUDGET, "default"


def project_limits(folder, window: int = WINDOW) -> dict:
    """The limits a project's sessions run with now, each with its source."""
    budget, bsrc = global_budget()
    orch, osrc, compact, csrc, pct = None, None, None, None, None
    for fn in SETTINGS:
        d = _json(Path(str(folder)) / ".claude" / fn) if folder else {}
        env = d.get("env") if isinstance(d.get("env"), dict) else {}
        if bsrc in ("default", "profile", "plugin option", "environment") and _tokens(env.get(BUDGET_KEY)):
            budget, bsrc = _tokens(env.get(BUDGET_KEY)), fn
        if orch is None and _tokens(env.get(ORCH_KEY)):
            orch, osrc = _tokens(env.get(ORCH_KEY)), fn
        if compact is None and _tokens(d.get(COMPACT_KEY)):
            compact, csrc = _tokens(d.get(COMPACT_KEY)), fn
        if pct is None and _tokens(env.get(PCT_KEY)) and _tokens(env.get(PCT_KEY)) <= 100:
            pct = (_tokens(env.get(PCT_KEY)), fn)
    if compact is None and pct:
        compact, csrc = int(window * pct[0] / 100), f"{PCT_KEY} in {pct[1]}"
    if compact is None:
        compact, csrc = int(window * COMPACT_SHARE), "ESTIMATED from the model's window"
    if orch and not orchestrator_budget_in_force():
        orch, osrc = None, f"the handoff budget ({ORCH_KEY} is set, but the installed context_watch does not read it)"
    elif orch is None and osrc is None and profile_orchestrator_budget_in_force():
        try:
            import gk_prefs as P
            v = _tokens(P.Reader().get(PROFILE_ORCH).value)
        except Exception:  # noqa: BLE001 - the profile is optional
            v = None
        if v and v < budget:          # it only ever lowers: a project's own smaller budget stands
            orch, osrc = v, "profile" if v != PROFILE_ORCH_DEFAULT else "default (context.orchestrator_budget)"
    return {"budget": budget, "budget_source": bsrc, "orchestrator_budget": orch or budget,
            "orchestrator_source": osrc or "the handoff budget", "compact_at": compact, "compact_source": csrc,
            "window": window}


def budget_for(limits: dict, kind: str) -> int:
    return limits["orchestrator_budget"] if kind == ORCHESTRATOR else limits["budget"]


# ---- one transcript -------------------------------------------------------------------------------------------
def scan(path) -> dict | None:
    """What one transcript says about its context: per model call (time, context), each prompt's time, each
    compaction (time, tokens before it, trigger) and the model. None when there is no transcript."""
    from interjector import roles as R
    try:
        p = Path(path)
        if not p.is_file():
            return None
        size = p.stat().st_size
    except (OSError, TypeError):
        return None
    events, seen, model = [], set(), ""
    try:
        with open(p, "rb") as fh:
            if size > MAX_TRANSCRIPT_BYTES:
                fh.seek(size - MAX_TRANSCRIPT_BYTES)
                fh.readline()
            for raw in fh:
                if b'"usage"' not in raw and b"compact_boundary" not in raw and b'"user"' not in raw:
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(d, dict) or d.get("isSidechain"):
                    continue
                ts = R.epoch(d.get("timestamp"))
                if d.get("type") == "assistant":
                    m = d.get("message") or {}
                    u = m.get("usage") if isinstance(m, dict) else None
                    if not isinstance(u, dict):
                        continue
                    mid = m.get("id") or d.get("uuid")
                    if mid in seen:
                        continue
                    seen.add(mid)
                    ctx = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                            "cache_creation_input_tokens"))
                    if ctx > 0:
                        events.append(("call", ts, ctx))
                        model = str(m.get("model") or model)
                elif d.get("type") == "system" and d.get("subtype") == "compact_boundary":
                    cm = d.get("compactMetadata") or {}
                    events.append(("compact", ts, int(cm.get("preTokens") or 0), str(cm.get("trigger") or "unknown")))
                elif R.is_new_work(d):
                    events.append(("prompt", ts, 0))
    except OSError:
        return None
    return {"events": events, "model": model}


def measure(scanned: dict | None, budget: int) -> dict | None:
    """One session's context figures against `budget` (MEASURED from its transcript)."""
    if not scanned or not any(e[0] == "call" for e in scanned["events"]):
        return None
    calls = [e for e in scanned["events"] if e[0] == "call"]
    times = [e[1] for e in scanned["events"] if e[1] is not None]
    start = min(c[2] for c in calls[:BASE_TURNS])
    growth, prompts, ctx, before, cross, cross_t, peak = [], 0, 0, None, None, None, 0
    compactions, compacted_over = [], []
    for e in scanned["events"]:
        if e[0] == "call":
            ctx = e[2]
            peak = max(peak, ctx)
            if cross is None and ctx >= budget:
                cross, cross_t = prompts, e[1]
        elif e[0] == "prompt":
            if before is not None and ctx >= before:
                growth.append(ctx - before)
            before = ctx if ctx else None
            prompts += 1
        else:
            pre = e[2] or ctx
            compactions.append({"ts": e[1], "tokens": pre, "trigger": e[3]})
            if pre >= budget:
                compacted_over.append(e[1])
            before, ctx = None, 0          # a new context window: growth is not measured across it
    first = min(times) if times else None
    return {
        "start": start, "peak": peak, "last": calls[-1][2], "model": scanned.get("model") or "",
        "prompts": prompts, "growth_median": _median(growth), "growth_p90": _p90(growth), "growth": growth,
        "prompts_to_budget": cross, "hours_to_budget": round((cross_t - first) / 3600, 2)
        if cross_t is not None and first is not None else None,
        "prompts_past_budget": prompts - cross if cross is not None else 0,
        "compactions": compactions, "compacted_over_budget": compacted_over,
        "first": first, "last_ts": max(times) if times else None,
    }


# ---- the sessions ---------------------------------------------------------------------------------------------
def orchestrators(store: dict) -> set:
    """Keys of the primaries that orchestrate, by the one rule core's hooks/gk_orchestrator.py keeps (the
    health check, the budget tuner and context_watch all ask it)."""
    import gk_orchestrator as GO
    return GO.orchestrator_keys(store)


def orchestrator_budget_in_force() -> bool:
    """Whether the installed core's context_watch reads the orchestrator's own budget yet. Until it does, an
    orchestrator runs on its project's ordinary budget, and that is the budget this check reports."""
    import gk_orchestrator as GO
    try:
        from interjector import ownerq as OQ
        script = OQ.core_script()
    except Exception:  # noqa: BLE001
        script = None
    return bool(script) and GO.honoured(Path(script).parent / "hooks")


PROFILE_ORCH, PROFILE_ORCH_DEFAULT = "context.orchestrator_budget", 150_000


def profile_orchestrator_budget_in_force() -> bool:
    """Whether the installed core's context_watch reads the profile's context.orchestrator_budget (core 1.81+)."""
    try:
        from interjector import ownerq as OQ
        script = OQ.core_script()
        return bool(script) and PROFILE_ORCH in (Path(script).parent / "hooks" / "context_watch.py").read_text(
            encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return False


def kind_of(key, rec, orch: set) -> str:
    from interjector import roles as R
    if rec.get("role") == R.SUB:
        return SUB
    return ORCHESTRATOR if key in orch else PRIMARY


def sessions(store: dict, entries, now: float, since_s: float = 7 * DAY_S, transcript=None) -> list:
    """One row per dispatched session started in the last `since_s`, or still running: its kind, project,
    record flags, whether it runs, and its transcript scan. `transcript(sessionId, project)` finds the file."""
    from interjector import roles as R
    transcript = transcript or R.transcript_path
    orch = orchestrators(store)
    rows = []
    for key, rec in store.items():
        if not isinstance(rec, dict) or rec.get("role") not in (R.PRIMARY, R.SUB):
            continue
        e = R.entry_for(entries, key, rec)
        live = isinstance(e, dict) and R._state(e) != "ended"
        started = R.epoch(rec.get("started"))
        if not live and started is not None and now - started > since_s:
            continue
        sid = rec.get("sessionId") or (None if str(key).startswith("name:") else key)
        tpath = transcript(sid, rec.get("project")) if sid else None
        kind = kind_of(key, rec, orch)
        rows.append({"key": key, "rec": rec, "entry": e, "live": live, "kind": kind,
                     "project": project_name(rec.get("project")), "folder": rec.get("project"),
                     "name": rec.get("name") or str(key), "scan": scan(tpath) if sid else None,
                     # a primary's recurring routine-check timers (#781)
                     "timers": RC.timers_of_file(tpath) if tpath and live and kind != SUB else []})
    return rows


# ---- the evaluation -------------------------------------------------------------------------------------------
def _finding(fid: str, kind: str, project: str, text: str, session=None, role=None, recommended=None) -> dict:
    return {"id": fid, "kind": kind, "project": project, "session": session, "role": role, "text": text,
            "recommended": recommended}


def _window_of(rows: list) -> int:
    big = any("[1m]" in str((r.get("m") or {}).get("model") or "") or (r.get("m") or {}).get("peak", 0) > WINDOW
              for r in rows)
    return LARGE_WINDOW if big else WINDOW


def evaluate(rows: list, now: float, limits_of=project_limits, blocks=(), poll_mtime=None, timers=(),
             max_replacements: int = 4, from_poll: bool = False, parent_gone=None, new_work=None,
             servers=(), task_targets=(), home=None, watch_lag=()) -> dict:
    """The findings, the per-project figures and the coverage from `rows` (sessions()). `blocks` are the guard
    log's rows of the last day, `poll_mtime` when poll.json was last written, `timers` the installed timers as
    (name, minutes, last ran), `servers` the running servers on older code (servers.outdated()),
    `task_targets` the registered timer tasks as (task, command, target script), `home` the real Gnomonkit home and
    `watch_lag` what the detached watcher raises although its beat moves (orchwatch.attention: (id, text)).
    `parent_gone(rec)` and `new_work(entry, since)` answer the record checks."""
    findings, projects, coverage = [], {}, {}
    by_project: dict = {}
    for r in rows:
        by_project.setdefault(r["project"], []).append(r)
    for name, prow in sorted(by_project.items()):
        folder = next((r["folder"] for r in prow if r["folder"]), None)
        pre = limits_of(folder, WINDOW)          # the budgets do not depend on the window; the compaction point may
        for r in prow:
            r["m"] = measure(r["scan"], budget_for(pre, r["kind"]))
        lim = dict(limits_of(folder, _window_of(prow)))
        auto = [c["tokens"] for r in prow if r["m"] for c in r["m"]["compactions"] if c["trigger"] == "auto"
                and c["tokens"]]
        if lim["compact_source"].startswith("ESTIMATED") and auto:
            lim["compact_at"] = _median(auto)              # where the harness compacted them: MEASURED
            lim["compact_source"] = f"MEASURED from {len(auto)} automatic compaction{'s' if len(auto) != 1 else ''}"
        kinds = {}
        for kind in KINDS:
            krows = [r for r in prow if r["kind"] == kind]
            measured = [r["m"] for r in krows if r["m"]]
            budget = budget_for(lim, kind)
            retired = [t for t in (_epoch(r["rec"].get("retired")) for r in krows)
                       if t is not None and now - t <= DAY_S]       # each retired primary is one replacement
            k = {"sessions": len(krows), "measured": len(measured), "budget": budget,
                 "start_median": _median([m["start"] for m in measured]),
                 "growth_median": _median([g for m in measured for g in m["growth"]]),
                 "growth_p90": _p90([g for m in measured for g in m["growth"]]),
                 "prompts_to_budget": _median([m["prompts_to_budget"] for m in measured
                                               if m["prompts_to_budget"] is not None]),
                 "hours_to_budget": _median([m["hours_to_budget"] for m in measured
                                             if m["hours_to_budget"] is not None]),
                 "compactions": sum(len(m["compactions"]) for m in measured),
                 "replacements_day": len(retired)}
            kinds[kind] = k
            coverage.setdefault(name, {})[kind] = {"sessions": len(krows), "measured": len(measured)}
            findings += _limit_findings(name, kind, k, lim, measured)
        projects[name] = {"limits": lim, "kinds": kinds, "folder": str(folder or "")}
        findings += _window_finding(name, lim)
        reps = kinds[ORCHESTRATOR]["replacements_day"] + kinds[PRIMARY]["replacements_day"]
        if reps > max_replacements:
            findings.append(_finding(f"replaced-often|{name}", "replaced-often", name,
                                     f"{name}: its primary was replaced {reps} times in the last day (more than "
                                     f"{max_replacements}); look at the budget-too-soon and start-heavy findings",
                                     recommended={"setting": BUDGET_KEY, "value": None}))
        current = _current_primary(prow)
        for r in prow:
            findings += _session_findings(r, lim, now, parent_gone, new_work, current)
    findings += _block_findings(blocks)
    if not from_poll and any(r["live"] and r["kind"] == ORCHESTRATOR for r in rows):
        # `poll_mtime` is the latest of the detached watcher's heartbeat and the poll's state file (checks_ran):
        # either one running is enough. Neither: the checks have stopped, and the watcher is what to look at.
        if poll_mtime is None or now - poll_mtime > POLL_STALE_MINUTES * 60:
            findings.append(_finding("poller-stopped", "poller-stopped", "all", checks_stopped_text(poll_mtime, now)))
    for tname, minutes, ran in timers:
        if ran is None or now - ran > TIMER_STALE_FACTOR * minutes * 60:
            ago = "never" if ran is None else f"{int((now - ran) // 60)} min ago"
            findings.append(_finding(f"watch-stopped|{tname}", "watch-stopped", "all",
                                     f"watch: the {tname} timer is installed but last ran {ago} (every {minutes} "
                                     f"min); reinstall it with `dispatch.py {tname} --install`"))
    for lag_id, text in watch_lag:
        findings.append(_finding(f"watch-lagging|{lag_id}", "watch-lagging", "all", text))
    for task, command, target in task_targets:
        why = target_problem(target, home)
        if why:
            findings.append(_finding(f"task-target|{task}", "task-target", "all",
                                     f"task: the scheduled task '{task}' runs {target or 'no script'}, which {why}; "
                                     f"register it again from the real home with `dispatch.py {command} --install`"))
    for sv in servers:
        name = str(sv.get("name") or "server")
        findings.append(_finding(f"server-outdated|{name}", "server-outdated", "all",
                                 f"server: the {name} server (pid {sv.get('pid')}) runs interjector "
                                 f"{sv.get('version') or 'of an unknown version'} but {sv.get('installed')} is "
                                 f"installed, so what the update brought is not live; "
                                 f"{sv.get('restart') or 'restart it the way it was started'}"))
    return {"findings": findings, "projects": projects, "coverage": coverage}


def _epoch(v):
    from interjector import roles as R
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return R.epoch(v)


def _limit_findings(name: str, kind: str, k: dict, lim: dict, measured: list) -> list:
    out = []
    budget = k["budget"]
    setting = ORCH_KEY if kind == ORCHESTRATOR else BUDGET_KEY
    crossed = [m["prompts_to_budget"] for m in measured if m["prompts_to_budget"] is not None]
    if len(crossed) >= 2 and k["prompts_to_budget"] is not None and k["prompts_to_budget"] < MIN_PROMPTS:
        want = _round_up((k["start_median"] or 0) + (k["growth_p90"] or 0) * MIN_PROMPTS)
        cap = lim["compact_at"] - WINDOW_GAP
        value = max(budget, min(want, cap)) if cap > budget else None
        why = (f"raise it to {_k(value)}" if value and value > budget else
               f"it cannot rise under the compaction point {_k(lim['compact_at'])}: raise that first, or trim the "
               "start load")
        out.append(_finding(f"budget-too-soon|{name}|{kind}", "budget-too-soon", name,
                            f"{name}: a {kind} session reaches its budget {_k(budget)} after a median "
                            f"{k['prompts_to_budget']} prompts (under {MIN_PROMPTS}); {why}", role=kind,
                            recommended={"setting": setting, "value": value if value and value > budget else None}))
    elif (len(measured) >= TREND_SESSIONS and k["start_median"] is not None and k["growth_median"]
          and k["growth_median"] > 0 and budget > k["start_median"]):
        # Too few sessions have reached the budget for budget-too-soon, but the pace they are on gets them there
        # before MIN_PROMPTS: say so now, before the first forced handoff.
        pace = (budget - k["start_median"]) / k["growth_median"]
        if pace < MIN_PROMPTS:
            want = _round_up((k["start_median"] or 0) + (k["growth_p90"] or k["growth_median"]) * MIN_PROMPTS)
            cap = lim["compact_at"] - WINDOW_GAP
            value = max(budget, min(want, cap)) if cap > budget else None
            why = (f"raise it to {_k(value)}" if value and value > budget else
                   f"it cannot rise under the compaction point {_k(lim['compact_at'])}: raise that first, or trim "
                   "the start load")
            out.append(_finding(f"budget-trend|{name}|{kind}", "budget-trend", name,
                                f"{name}: {kind} sessions start at {_k(k['start_median'])} and grow "
                                f"{_k(k['growth_median'])} a prompt, so they will reach the budget {_k(budget)} in about "
                                f"{int(pace)} prompts (under {MIN_PROMPTS}) and too few have been forced to hand off "
                                f"to say so yet; {why}", role=kind,
                                recommended={"setting": setting, "value": value if value and value > budget else None}))
    if k["start_median"] is not None and k["start_median"] > START_SHARE * budget:
        out.append(_finding(f"start-heavy|{name}|{kind}", "start-heavy", name,
                            f"{name}: a {kind} session starts at {_k(k['start_median'])}, "
                            f"{round(100 * k['start_median'] / budget)}% of its budget {_k(budget)}; trim the start "
                            "load (tool and skill lists, session-start text, the handoff's reading list)", role=kind))
    return out


def _window_finding(name: str, lim: dict) -> list:
    """window-close, only for a compaction point that is set or was seen: an estimate from a window the pass
    cannot see is not evidence enough to wake anyone."""
    out = []
    if str(lim.get("compact_source") or "").startswith("ESTIMATED"):
        return out
    for kind, budget in ((PRIMARY, lim["budget"]), (ORCHESTRATOR, lim["orchestrator_budget"])):
        if kind == ORCHESTRATOR and budget == lim["budget"]:
            continue
        gap = lim["compact_at"] - budget
        if gap >= WINDOW_GAP:
            continue
        want = budget + WINDOW_GAP
        rec = ({"setting": COMPACT_KEY, "value": want} if want <= lim["window"] else
               {"setting": ORCH_KEY if kind == ORCHESTRATOR else BUDGET_KEY,
                "value": lim["compact_at"] - WINDOW_GAP})
        where = "under" if gap < 0 else f"only {_k(gap)} above"
        out.append(_finding(f"window-close|{name}|{kind}", "window-close", name,
                            f"{name}: the compaction point {_k(lim['compact_at'])} ({lim['compact_source']}) is "
                            f"{where} the {'orchestrator ' if kind == ORCHESTRATOR else ''}budget {_k(budget)}, so a "
                            f"session can be compacted before it hands off; set {rec['setting']} to "
                            f"{_k(rec['value'])}", role=kind, recommended=rec))
    return out


def _current_primary(prow: list) -> dict | None:
    """The project's primary now: of its rows, the newest running primary (or orchestrator) no handoff retired
    and nothing stopped. None when none runs."""
    live = [r for r in prow if r["kind"] != SUB and r["live"] and not r["rec"].get("retired")
            and not r["rec"].get("stopped")]
    return max(live, key=lambda r: str(r["rec"].get("started") or ""), default=None)


def _orphan_text(name: str, who: str, why: str, current: dict | None) -> str:
    """The orphan-sub finding's text, naming the primary to hand the sub to (#707)."""
    if current is None:
        return (f"{name}: the sub {who} runs with no parent ({why}), and no primary of {name} runs: start one, "
                "then hand the sub's work to it")
    sid = str(current["rec"].get("sessionId") or current["key"])
    return (f"{name}: the sub {who} runs with no parent ({why}); hand it to {current['name']} ({sid}), the "
            f"project's primary now: tell the sub to report there (`say`), and the primary what it was doing")


def _session_findings(r: dict, lim: dict, now: float, parent_gone, new_work, current: dict | None = None) -> list:
    from interjector import roles as R
    out, m, rec, who = [], r.get("m"), r["rec"], r["name"]
    name, key = r["project"], r["key"]
    budget = budget_for(lim, r["kind"])
    retired = _epoch(rec.get("retired"))
    if m:
        early = [t for t in m["compacted_over_budget"] if t is not None and (retired is None or t < retired)]
        if early:
            out.append(_finding(f"compacted-before-handoff|{key}", "compacted-before-handoff", name,
                                f"{name}: {who} was compacted past its budget {_k(budget)} before it handed off; "
                                f"keep the compaction point at least {_k(WINDOW_GAP)} above the budget",
                                session=who, role=r["kind"],
                                recommended={"setting": COMPACT_KEY, "value": budget + WINDOW_GAP}))
        if (r["live"] and retired is None and not rec.get("done") and m["last"] >= budget
                and m["prompts_past_budget"] >= OVER_PROMPTS):
            out.append(_finding(f"over-budget|{key}", "over-budget", name,
                                f"{name}: {who} is {m['prompts_past_budget']} prompts past its budget {_k(budget)} "
                                f"at {_k(m['last'])} and has not handed off", session=who, role=r["kind"]))
    if (m and r["live"] and retired is None and not rec.get("done") and NEAR_SHARE * budget <= m["last"] < budget
            and m["growth_median"]):
        left = (budget - m["last"]) / m["growth_median"]
        if left < NEAR_PROMPTS:
            out.append(_finding(f"budget-near|{key}", "budget-near", name,
                                f"{name}: {who} is at {_k(m['last'])} of its budget {_k(budget)}, about "
                                f"{max(1, int(left))} prompts from a forced handoff at its own pace",
                                session=who, role=r["kind"]))
    if r["live"] and retired is None and r["kind"] != SUB:
        for i, t in enumerate(r.get("timers") or []):
            out.append(_finding(f"routine-timer|{key}|{i}", "routine-timer", name,
                                RC.finding_text(who, name, t), session=who, role=r["kind"]))
    if r["live"] and retired is not None and new_work and new_work(r["entry"], rec.get("retired")):
        out.append(_finding(f"retired-input|{key}", "retired-input", name,
                            f"{name}: {who} was retired by a handoff but still receives input; forward it to the "
                            "successor", session=who, role=r["kind"]))
    if r["live"] and r["kind"] == SUB and not rec.get("done") and parent_gone:
        why = parent_gone(rec)
        if not why and rec.get("carried_untold"):
            # A handoff moved its record to the successor but could not tell it: the sub still reports to the
            # session it started under, which no longer reads its messages (#707).
            why = (f"a handoff moved it to {rec.get('parent') or 'the successor'} but could not tell it "
                   f"({rec['carried_untold']}), so it still reports to {rec.get('carried_from') or 'the retired one'}")
        if why:
            f = _finding(f"orphan-sub|{key}", "orphan-sub", name, _orphan_text(name, who, why, current),
                         session=who, role=SUB)
            f["hand_to"] = current["name"] if current else None
            out.append(f)
    return out


def _correct_refusals() -> frozenset:
    """The (block, rule) pairs whose repeats are the guard working as designed (gk_blocks.CORRECT_REFUSALS)."""
    try:
        import gk_blocks as BL
        return frozenset(BL.CORRECT_REFUSALS)
    except Exception:  # noqa: BLE001 - an older or missing copy: the same two pairs
        return frozenset({("grants", "unlisted-address"), ("grants", "dispatch-unidentified")})


def _answered_refusals(rows) -> set:
    """Positions of the refusals the session answered with the acknowledged re-issue (gk_blocks.acknowledged)."""
    try:
        import gk_blocks as BL
        return set(BL.acknowledged(rows))
    except Exception:  # noqa: BLE001 - an older or missing copy: none are left out
        return set()


def _block_findings(blocks) -> list:
    """guard-repeats findings. An acknowledged re-issue's own row is not a refusal, and a refusal its session
    answered with the acknowledged re-issue is not counted (#902): the finding says how many it left out."""
    counts: dict = {}
    correct = _correct_refusals()
    rows = [b for b in blocks or () if isinstance(b, dict)]
    answered = _answered_refusals(rows)
    for i, b in enumerate(rows):
        if (b.get("block") and b.get("outcome") != "acknowledged"
                and (str(b.get("block")), str(b.get("rule") or "")) not in correct):
            c = counts.setdefault((str(b.get("block")), str(b.get("rule") or "")), [0, set(), 0])
            if i in answered:
                c[2] += 1
                continue
            c[0] += 1
            if b.get("session"):
                c[1].add(str(b["session"]))
    out = []
    for (block, rule), (n, who, acked) in sorted(counts.items()):
        if n >= BLOCK_REPEATS:
            sessions_n = len(who)
            advice = ("a guard that keeps blocking is probably a bug: give it a builder"
                      if block not in FORMAT_GUARDS else
                      "this guard is a format rule, not a fault (the refusal names the file route): make sure "
                      "sessions and subagents are told at start; a builder only if the refusal text is wrong")
            left_out = (f" ({acked} more {'was' if acked == 1 else 'were'} followed by the acknowledged re-issue "
                        f"in the same session and {'is' if acked == 1 else 'are'} not counted)") if acked else ""
            out.append(_finding(f"guard-repeats|{block}|{rule}", "guard-repeats", "all",
                                f"guards: {block} ({rule or 'no rule'}) refused {n} calls in the last day in "
                                f"{sessions_n} session{'s' if sessions_n != 1 else ''}{left_out}; {advice}"))
    return out


# ---- the run --------------------------------------------------------------------------------------------------
def every_hours() -> float:
    from interjector import roles as R
    try:
        return float(R.setting("health_every_hours"))
    except (TypeError, ValueError, KeyError):
        return 4.0


def due(state: dict, now: float, hours: float | None = None) -> bool:
    hours = every_hours() if hours is None else hours
    ran = state.get("ran")
    return not isinstance(ran, (int, float)) or now - ran + 60 >= hours * 3600


def _poll_mtime():
    try:
        return (dispatch_dir() / "poll.json").stat().st_mtime
    except OSError:
        return None


def watch_beat():
    """When the detached watcher (interjector/orchwatch.py) last ran a pass: its heartbeat, or None."""
    try:
        from interjector import orchwatch as OW
        beat = OW.load_state().get("beat")
        return float(beat) if isinstance(beat, (int, float)) else None
    except Exception:  # noqa: BLE001 - no heartbeat readable: as if it never ran
        return None


def checks_ran():
    """When the orchestrator's checks last ran: the latest of the watcher's heartbeat and the poll's state file."""
    seen = [t for t in (watch_beat(), _poll_mtime()) if isinstance(t, (int, float))]
    return max(seen) if seen else None


def checks_stopped_text(last, now: float) -> str:
    ago = "never" if last is None else f"{int((now - last) // 60)} min ago"
    return (f"checks: an orchestrator runs but neither the detached watcher (`dispatch.py watch`) nor a poll has run "
            f"a pass (last: {ago}), so no finding reaches the orchestrator; check the watcher's timer "
            "(`dispatch.py watch --install`, and `dispatch.py watch` once by hand to see it run); do not start a poll "
            "in the orchestrator's session")


def installed_timers() -> list:
    """(command, minutes, last ran) of the limit-resume, usage-watch and watcher timers that are installed here."""
    from interjector import limitresume as LR
    from interjector import orchwatch as OW
    from interjector import roles as R
    from interjector import usagewatch as UW
    out = []
    for timer, minutes, state in ((LR.TIMER, R.setting("limit_resume_every_minutes"), LR.load_state),
                                  (UW.TIMER, UW.EVERY_MINUTES, UW.load_state)):
        if LR.launcher_path(timer).is_file():
            st = state() or {}
            seen = [t for t in (LR.epoch(st.get("checked")), LR.epoch(st.get("ran"))) if t is not None]
            out.append((timer["command"], int(minutes or 5), max(seen) if seen else None))
    if LR.launcher_path(OW.TIMER).is_file() and GR.orchestrator_project()[0]:   # no orchestrator: it runs nothing
        out.append((OW.TIMER["command"], OW.EVERY_MINUTES, watch_beat()))
    return out


WATCH_ALERT_IDS = ("poller-stopped", "watch-stopped|watch")


def watch_lag_rows(now: float) -> list:
    """orchwatch.attention for the watcher's state, while its timer is installed; [] otherwise or unreadable."""
    try:
        from interjector import limitresume as LR
        from interjector import orchwatch as OW
        if not LR.launcher_path(OW.TIMER).is_file():
            return []
        return OW.attention(OW.load_state(), now)
    except Exception:  # noqa: BLE001 - a health run never fails on the watcher's state
        return []


def watcher_findings(state: dict | None) -> list:
    """The findings of a health run that say the watcher (or every check) has stopped, or that its task runs a
    wrong script: what goes to the orchestrator by the health check's own path, not through the watcher."""
    from interjector import orchwatch as OW
    out = []
    for f in (state or {}).get("findings") or []:
        fid = str(f.get("id") or "") if isinstance(f, dict) else ""
        if fid in WATCH_ALERT_IDS or fid == "task-target|" + OW.TASK_NAME:
            out.append(f)
    return out


def target_problem(target, home=None) -> str:
    """Why a timer task's script is wrong (it is missing, or outside the Gnomonkit home), or an empty string."""
    if not target:
        return "has no script to run"
    home = Path(home if home is not None else GR.gnomonkit_home())
    try:
        path = Path(target)
        inside = home.resolve() in path.resolve().parents
    except (OSError, ValueError):
        return "is not a usable path"
    if not path.is_file():
        return "does not exist"
    if not inside:
        return f"is outside the Gnomonkit home {home}"
    return ""


def task_script(xml: str) -> str:
    """The .py script a registered task runs, read from its XML definition ('' when it names none)."""
    import re
    from xml.sax.saxutils import unescape
    m = re.search(r"<Arguments>(.*?)</Arguments>", xml or "", re.S)
    args = unescape(m.group(1)) if m else ""
    quoted = re.findall(r'"([^"]+\.py)"', args)
    return (quoted or re.findall(r"(\S+\.py)\b", args) or [""])[-1]


def registered_targets(run=None) -> list:
    """(task, command, script) of each timer task registered here (Windows only; read-only: `schtasks /Query`).
    A task that is not registered, or that cannot be read, is left out."""
    if os.name != "nt" or (run is None and os.environ.get("PYTEST_CURRENT_TEST")):
        return []                         # a test run never reads the real task scheduler either
    from interjector import limitresume as LR
    from interjector import orchwatch as OW
    from interjector import usagewatch as UW
    run = run or subprocess.run
    out = []
    for timer in (TIMER, LR.TIMER, UW.TIMER, OW.TIMER):
        try:
            r = run(["schtasks", "/Query", "/TN", timer["task"], "/XML"], capture_output=True, text=True,
                    errors="replace", timeout=30, stdin=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0 and r.stdout:
            out.append((timer["task"], timer["command"], task_script(r.stdout)))
    return out


def outdated_servers() -> list:
    try:
        from interjector import servers as SV
        return SV.outdated()
    except Exception:  # noqa: BLE001 - the server records are optional
        return []


def recent_blocks(now: float) -> list:
    try:
        import gk_blocks as BL
        return BL.recent(now, DAY_S)
    except Exception:  # noqa: BLE001 - the guard log is optional
        return []


def block_examples(finding, ran) -> list:
    """For a guard-repeats finding, its rule's most recent refused-call summaries as one "recent: ..." line,
    read from the local block log for the day before the run. Only the local text report shows them: they are
    never part of a finding, so health.json, the board and session wake-ups do not carry them."""
    fid = str((finding or {}).get("id") or "") if isinstance(finding, dict) else ""
    if not fid.startswith("guard-repeats|"):
        return []
    try:
        import gk_blocks as BL
        _kind, block, rule = (fid.split("|", 2) + ["", ""])[:3]
        now = ran if isinstance(ran, (int, float)) else time.time()
        text = BL.examples_text(BL.examples(BL.recent(now, DAY_S), block, rule))
        return [text] if text else []
    except Exception:  # noqa: BLE001 - an older or missing guard log: no examples
        return []


def changes(limit: int | None = CHANGES_SHOWN, declines: bool = False) -> list:
    """The logged limit changes, newest last; with `declines`, the owner's declined recommendations instead."""
    rows = []
    try:
        with open(changes_path(), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and bool(r.get("declined")) == declines:
                    rows.append(r)
    except OSError:
        return []
    return rows[-limit:] if limit else rows


SEVERITY = {"compacted-before-handoff": "alert", "over-budget": "alert", "orphan-sub": "alert",
            "retired-input": "alert", "poller-stopped": "alert", "watch-stopped": "alert",
            "task-target": "alert", "replaced-often": "alert",
            "server-outdated": "alert", "ci-share-over": "alert", "ci-usage-stale": "alert"}   # every other: warn


def _orchestrator_of(rows: list) -> dict | None:
    """The running orchestrator a recommendation's answer goes to: {session, name}, else None."""
    live = [r for r in rows if r["live"] and r["kind"] == ORCHESTRATOR and not r["rec"].get("retired")]
    live.sort(key=lambda r: str(r["rec"].get("started") or ""))
    if not live:
        return None
    r = live[-1]
    return {"session": str(r["rec"].get("sessionId") or r["key"]), "name": r["name"]}


def _settle(findings: list, declined: list) -> None:
    """Give each finding its severity, its answer item and whether the owner declined its value."""
    no = {(str(d.get("finding")), d.get("value")) for d in declined}
    for f in findings:
        f["severity"] = SEVERITY.get(f["kind"], "warn")
        rec = f.get("recommended") or {}
        f["item"] = ITEM + f["id"]
        f["declined"] = bool(rec.get("value")) and (f["id"], rec.get("value")) in no


def run(entries, store: dict, now: float | None = None, from_poll: bool = False, save: bool = True,
        transcript=None, **kw) -> dict:
    """One pass: evaluate every session and write health.json. Returns what it wrote."""
    from interjector import roles as R
    now = time.time() if now is None else now
    t0 = time.time()
    rows = sessions(store, entries, now, transcript=transcript)
    kw.setdefault("blocks", recent_blocks(now))
    kw.setdefault("poll_mtime", checks_ran())          # the watcher's heartbeat or the poll, whichever is later
    kw.setdefault("timers", installed_timers())
    kw.setdefault("servers", outdated_servers())
    kw.setdefault("task_targets", registered_targets())
    kw.setdefault("watch_lag", watch_lag_rows(now))
    kw.setdefault("max_replacements", int(R.setting("health_max_replacements")))
    kw.setdefault("parent_gone", lambda rec: R.parent_gone(rec, store, entries))
    kw.setdefault("new_work", R.new_work_since)
    out = evaluate(rows, now, from_poll=from_poll, **kw)
    out["ci_budget"] = ci_budget(now, fetch=not kw.get("dry_run"))
    out["findings"] += ci_findings(out["ci_budget"])
    out["findings"] += nudge_findings()
    out["findings"] += judge_findings()
    _settle(out["findings"], changes(None, declines=True))
    if save and not kw.get("dry_run"):
        auto_raise(out, now)                # the owner's standing rule, when one is set; else nothing
    try:
        from interjector import startload as SL
        out["start_load"] = SL.review(out, rows)
        for f in out["findings"]:
            if f["kind"] == "start-heavy" and SL.summary(out["start_load"].get(f["project"])):
                f["text"] += f". What it loads, estimated: {SL.summary(out['start_load'][f['project']])}"
    except Exception:  # noqa: BLE001 - the review never fails the pass
        out["start_load"] = {}
    plan = plan_status(now, refresh=save and not kw.get("dry_run"), refresher=kw.get("plan_refresher"))
    state = {"ran": now, "took_s": round(time.time() - t0, 2), "from": "poll" if from_poll else "check",
             "every_hours": every_hours(), "sessions": len(rows), **out, "changes": changes(),
             "orchestrator": _orchestrator_of(rows), "folder_permissions": folder_permissions(now),
             "login": login_view(now), "plan": plan, "notes": notes()}
    if save:
        save_state(state)
    return state


def notes() -> list:
    """Information for the owner that is not a fault and asks for nothing: shown once on the status view, never a
    finding. Today: no projects root set (the board's project list then comes from the session and folder-trust
    records alone)."""
    out = []
    try:
        if not GR.default_root():
            out.append("projects root: none set, so the board lists the projects its session and folder-trust "
                       "records name; set projects.root in the personal profile (or GNOMONKIT_PROJECTS_ROOT) to "
                       "add every folder under it")
    except Exception:  # noqa: BLE001 - a note never fails the pass
        pass
    return out


def ci_budget(now: float | None = None, fetch: bool = True) -> dict | None:
    """Each project's hosted CI minutes this month against its reserved share (hooks/gk_cibudget.py), after
    reading the account's usage report again when it is due and `fetch`. None while no shares are set."""
    try:
        import gk_cibudget as CB
        cfg = CB.settings()
        if not cfg["shares"]:
            return None
        return CB.report(cfg, CB.refresh(cfg, now) if fetch else CB.load_cache(), now)
    except Exception:  # noqa: BLE001 - the health check runs whatever the report holds
        return None


def judge_findings(status=None) -> list:
    """dispatch.watch_judge is on but the watcher's secretary runs on rules alone (no usable route, or no passed
    trial for it on this machine): one warn finding that says why, so the setting is not silently ignored.
    `status()` returns secretary.status's dict (injected by tests)."""
    from interjector import roles as R
    try:
        if not R.setting("watch_judge"):
            return []
        if status is None:
            from interjector import secretary as SEC
            from interjector import wakedigest as WD
            st = SEC.status(SEC.settings(), local_argv=WD.command(R.setting("wake_digest_command")))
        else:
            st = status()
    except Exception:  # noqa: BLE001 - settings unreadable: nothing to say
        return []
    if st.get("active"):
        return []
    return [_finding("judge-rules-only", "judge-rules-only", "all",
                     f"dispatch.watch_judge is on but the watcher's secretary runs on rules alone: {st.get('why')} "
                     "(`dispatch.py watch --status`)")]


def nudge_findings() -> list:
    """The turn-end nudge holds only for work the keep-working pass recorded: with the nudge on and keep_working
    off it never holds, so a primary with startable work can go idle unseen. One finding names the combination."""
    from interjector import roles as R
    try:
        on = bool(R.setting("turn_end_nudge")) and bool(R.setting("keep_working"))
        if not R.setting("turn_end_nudge") or on:
            return []
    except Exception:  # noqa: BLE001 - settings unreadable: nothing to say
        return []
    return [_finding("nudge-blind", "nudge-blind", "all",
                     "the turn-end nudge is on but dispatch.keep_working is off, so no startable work is recorded "
                     "and the nudge never holds a turn end; turn keep_working on, or the nudge off")]


def ci_findings(rep: dict | None) -> list:
    """A finding for each project near or past its hosted-CI share, and one when the use can't be read."""
    if not isinstance(rep, dict) or not rep.get("on"):
        return []
    import gk_cibudget as CB
    if rep.get("state") == CB.UNKNOWN:
        return [_finding("ci-usage-unknown", "ci-usage-unknown", "all",
                         f"hosted CI: this month's use can't be read ({rep.get('error') or 'no report'}), so the "
                         "shares are not enforced; the account's own spending limit is the only stop until it can")]
    out = []
    if rep.get("stale"):
        out.append(_finding(f"ci-usage-stale|{rep['month']}", "ci-usage-stale", "all",
                            f"hosted CI: {CB.stale_text(rep)}, so only the shares already used up are enforced; "
                            "the others are not until the report can be read again (check that the gh login may "
                            "read the account's billing)"))
    for row in rep.get("rows", []) + ([rep["pool"]] if rep.get("pool") else []):
        if row.get("state") == CB.OVER:
            out.append(_finding(f"ci-share-over|{row['project']}|{rep['month']}", "ci-share-over", row["project"],
                                f"hosted CI: {CB.row_text(row, rep['month'])}; new hosted runs there are refused "
                                "until next month: tell its primary to keep to local checks"))
        elif row.get("state") == CB.NEAR:
            out.append(_finding(f"ci-share-near|{row['project']}|{rep['month']}", "ci-share-near", row["project"],
                                f"hosted CI: {CB.row_text(row, rep['month'])}, past {rep.get('warn_pct')}%; tell its "
                                "primary to prefer local checks before the share runs out"))
    return out


def folder_permissions(now: float | None = None, run: bool = True) -> dict | None:
    """The folder permissions monitor's last pass (hooks/gk_trustwatch.py), cut to what the health view shows: a
    fresh one from the poll, else a pass that saves nothing. None when it can't be read."""
    try:
        import gk_trustwatch as TM
        r = TM.current(now) if run else TM.last_result(now, 6 * 3600.0)
        if r is None:
            return None
    except Exception:  # noqa: BLE001 - the health check runs whatever the monitor's files hold
        return None
    return {"ran": r.get("ran"), "checked": r.get("checked"), "broken": r.get("broken"),
            "informational": r.get("informational"), "ignored": len(r.get("ignored") or []),
            "complete": r.get("complete", True), "work_list": r.get("work_list"), "took_s": r.get("took_s"),
            "findings": [{"project": f.get("project"), "severity": f.get("severity"), "days": f.get("days"),
                          "kinds": f.get("kinds"), "text": f.get("text"),
                          "fixes": [{"kind": g.get("kind"), **(g.get("data") or {})} for g in f.get("gaps") or []]} for f in r.get("findings") or []],
            "cleared": [{"project": c.get("project"), "text": c.get("text")} for c in r.get("cleared") or []]}


def login_view(now: float | None = None) -> dict | None:
    """The sign-in watch's last pass from the poll (hooks/gk_loginwatch.py), cut to what the health view shows:
    its state, the end dates, the lapse and the recovery's counts. None when the poll has not run it lately."""
    try:
        import gk_loginwatch as LW
        r = LW.last_result(now)
    except Exception:  # noqa: BLE001 - the health check runs whatever the watch's file holds
        return None
    if not isinstance(r, dict):
        return None
    rec = r.get("recovery") if isinstance(r.get("recovery"), dict) else {}
    return {"ran": r.get("ran"), "state": r.get("state"), "text": r.get("text"), "steps": r.get("steps") or [],
            "earliest": r.get("earliest_local"), "expires": r.get("expires_local"), "days_left": r.get("days_left"),
            "lapse": r.get("lapse"), "lapses": r.get("lapses") or [],
            "recovery": {"counts": rec.get("counts") or {}, "signed_out": rec.get("signed_out") or [],
                         "unverified": rec.get("unverified") or [],
                         "still_signed_out": rec.get("still_signed_out") or [],
                         "skipped": rec.get("skipped") or []},
            "attention": bool(LW.needs_attention(r))}


def plan_status(now: float | None = None, refresh: bool = True, refresher=None) -> dict | None:
    """The plan status file (hooks/gk_planstatus.py), after its daily refresh when one is due and `refresh`: the
    health check's timer is what runs `gnomonkit plan refresh` once a day. Cut to what the health view and the
    board show. The refresh also records the watcher's judge route and why (the secretary's own choice). None when
    it can't be read."""
    try:
        import gk_planstatus as PS
        res = None
        if refresh and refresher is not None:
            res = refresher(now)
        elif refresh and PS.due(now):
            res = PS.refresh_if_due(now, judge=judge_route())
        if refresh:
            error = res.get("error") if isinstance(res, dict) else None
        else:
            # a reader (the board) refreshes nothing: the last health pass's failure, if any, is what it shows. A
            # failed refresh leaves the file due, so every pass tries again and records the newest reason.
            saved = (load_state().get("plan") or {}) if PS.due(now) else {}
            error = saved.get("refresh_error") if isinstance(saved, dict) else None
        return PS.view(now=now, error=error if isinstance(error, str) and error else None)
    except Exception:  # noqa: BLE001 - the health check runs whatever the plan file holds
        return None


def judge_route() -> dict | None:
    """The watcher's judge as the secretary chooses it now ({on, route, model, active, why}); None when it can't be
    worked out (the plan file then keeps its last reading)."""
    try:
        from interjector import secretary as SEC
        st = SEC.status()
        return st if isinstance(st, dict) else None
    except Exception:  # noqa: BLE001
        return None


def run_if_due(entries_fn, store_fn, now: float | None = None, from_poll: bool = False) -> dict:
    """The last run's state, after a new pass when one is due. `entries_fn` and `store_fn` are only called
    then, so a poll that finds nothing due reads one small file."""
    now = time.time() if now is None else now
    state = load_state()
    if due(state, now):
        state = run(entries_fn(), store_fn(), now, from_poll=from_poll)
    return state


# ---- applying a recommendation (the orchestrator's act, never the pass's) -------------------------------------
def _tracked(path: Path) -> bool | None:
    """True when git tracks `path`; None when git cannot say (no git, not a repository)."""
    try:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", path.name], cwd=str(path.parent),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0


def apply(finding_id: str, by: str = "", now: float | None = None, dry_run: bool = False,
          state: dict | None = None, cap: int | None = None) -> dict:
    """Write the last run's recommended value for `finding_id` into its project's .claude/settings.local.json
    and log the change. `cap` holds the value to at most that many tokens (the auto-raise rule's). Returns
    {"ok": bool, "why": text, "change": the logged row or None}."""
    now = time.time() if now is None else now
    state = load_state() if state is None else state
    f = next((x for x in state.get("findings") or [] if x.get("id") == finding_id), None)
    if f is None:
        return {"ok": False, "why": f"no finding {finding_id!r} in the last run", "change": None}
    rec = f.get("recommended") or {}
    setting, value = rec.get("setting"), _tokens(rec.get("value"))
    if cap and value:
        value = min(value, cap)
    folder = ((state.get("projects") or {}).get(f.get("project")) or {}).get("folder")
    if setting not in (BUDGET_KEY, ORCH_KEY, COMPACT_KEY) or not value:
        return {"ok": False, "why": "this finding has no value to apply; it needs a person's look", "change": None}
    if setting == ORCH_KEY and not orchestrator_budget_in_force():
        return {"ok": False, "why": f"the installed context_watch does not read {ORCH_KEY} yet, so the value would "
                                    "change nothing; it waits for that core update", "change": None}
    if not folder or not Path(folder).is_dir():
        return {"ok": False, "why": "the project's folder is not known or is gone", "change": None}
    path = Path(folder) / ".claude" / "settings.local.json"
    if path.is_file() and _tracked(path):
        return {"ok": False, "why": f"git tracks {path.name} in this project; change it by pull request", "change": None}
    data = _json(path) if path.is_file() else {}
    if path.is_file() and not data and path.stat().st_size > 2:
        return {"ok": False, "why": f"{path.name} is not valid JSON; nothing was changed", "change": None}
    if setting == COMPACT_KEY:
        old = data.get(COMPACT_KEY)
        data[COMPACT_KEY] = value
    else:
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        old = env.get(setting)
        env[setting] = str(value)
        data["env"] = env
    change = {"ts": now, "project": f.get("project"), "setting": setting, "old": old, "new": value,
              "finding": finding_id, "by": by or "orchestrator"}
    if dry_run:
        return {"ok": True, "why": "dry run: nothing written", "change": change}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            shutil.copy2(path, path.with_name(path.name + time.strftime(".%Y%m%d-%H%M%S.bak", time.localtime(now))))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        changes_path().parent.mkdir(parents=True, exist_ok=True)
        with open(changes_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(change) + "\n")
    except OSError as e:
        return {"ok": False, "why": f"could not write ({e.__class__.__name__})", "change": None}
    return {"ok": True, "why": f"{setting} {old if old is not None else 'unset'} -> {value} in {path.name}",
            "change": change}


def auto_cap() -> int:
    """The owner's standing rule: the most a budget may be raised to without asking (dispatch.budget_auto_raise_cap,
    tokens); 0 while none is set, and then nothing changes by itself."""
    try:
        from interjector import roles as R
        return int(R.setting("budget_auto_raise_cap") or 0)
    except Exception:  # noqa: BLE001 - no setting is no rule
        return 0


def auto_raise(state: dict, now: float, cap: int | None = None) -> list:
    """Apply the budget recommendations the owner's rule allows. Each is held to the cap, skipped when it would not
    raise the budget, when that project's setting was changed in the last AUTO_COOLDOWN_S, or when the owner declined
    that value. Returns the logged change rows; with no cap set, [] and nothing is touched."""
    cap = auto_cap() if cap is None else cap
    if not cap or cap <= 0:
        return []
    done, past = [], changes(None)
    no = {(str(d.get("finding")), d.get("value")) for d in changes(None, declines=True)}
    for f in list(state.get("findings") or []):
        rec = f.get("recommended") or {}
        if f.get("kind") not in AUTO_KINDS or f.get("declined") or not _tokens(rec.get("value")):
            continue
        lim = ((state.get("projects") or {}).get(f.get("project")) or {}).get("limits") or {}
        now_value = _current(lim, rec.get("setting"))
        value = min(_tokens(rec.get("value")), cap)
        if (now_value is not None and value <= now_value) or (f["id"], value) in no:
            continue
        if any(c.get("project") == f.get("project") and c.get("setting") == rec.get("setting")
               and now - float(c.get("ts") or 0) < AUTO_COOLDOWN_S for c in past + done):
            continue
        out = apply(f["id"], by=AUTO_BY, now=now, state=state, cap=cap)
        if out.get("change"):
            done.append(out["change"])
    return done


AUTO_BY = "auto-rule"


def undo(selector: str = "latest", by: str = "", now: float | None = None) -> dict:
    """Put a logged change back: `selector` is "latest" or the change's timestamp. The old value returns (the key
    is removed when there was none), the undo is logged, and an undone auto-rule value is declined so the rule does
    not apply it again."""
    now = time.time() if now is None else now
    rows = [c for c in changes(None) if not c.get("undo_of")]
    undone = {c.get("undo_of") for c in changes(None) if c.get("undo_of")}
    rows = [c for c in rows if c.get("ts") not in undone]
    c = rows[-1] if selector == "latest" and rows else next(
        (x for x in rows if str(x.get("ts")) == str(selector) or str(int(x.get("ts") or 0)) == str(selector)), None)
    if c is None:
        return {"ok": False, "why": "no such logged change to undo", "change": None}
    state = load_state()
    folder = ((state.get("projects") or {}).get(c.get("project")) or {}).get("folder")
    if not folder or not Path(folder).is_dir():
        return {"ok": False, "why": "the project's folder is not known or is gone", "change": None}
    path = Path(folder) / ".claude" / "settings.local.json"
    if path.is_file() and _tracked(path):
        return {"ok": False, "why": f"git tracks {path.name} in this project; change it by pull request", "change": None}
    data = _json(path) if path.is_file() else {}
    setting, old = c.get("setting"), c.get("old")
    if setting == COMPACT_KEY:
        cur = data.get(COMPACT_KEY)
        if old is None:
            data.pop(COMPACT_KEY, None)
        else:
            data[COMPACT_KEY] = old
    else:
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        cur = env.get(setting)
        if old is None:
            env.pop(setting, None)
        else:
            env[setting] = old
        data["env"] = env
    row = {"ts": now, "project": c.get("project"), "setting": setting, "old": cur, "new": old,
           "undo_of": c.get("ts"), "by": by or "owner"}
    try:
        if path.is_file():
            shutil.copy2(path, path.with_name(path.name + time.strftime(".%Y%m%d-%H%M%S.bak", time.localtime(now))))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        with open(changes_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
            if c.get("by") == AUTO_BY and c.get("finding"):
                fh.write(json.dumps({"ts": now, "project": c.get("project"), "finding": c.get("finding"),
                                     "value": c.get("new"), "declined": True, "by": "undo"}) + "\n")
    except OSError as e:
        return {"ok": False, "why": f"could not write ({e.__class__.__name__})", "change": None}
    return {"ok": True, "why": f"{setting} {cur if cur is not None else 'unset'} -> "
                               f"{old if old is not None else 'unset'} in {path.name}", "change": row}


def decline(finding_id: str, by: str = "", now: float | None = None) -> dict:
    """Record that the owner declined this finding's recommended value: it stays in the findings, marked
    declined, and wakes nobody again until the pass recommends a different value."""
    now = time.time() if now is None else now
    f = next((x for x in load_state().get("findings") or [] if x.get("id") == finding_id), None)
    if f is None:
        return {"ok": False, "why": f"no finding {finding_id!r} in the last run"}
    value = (f.get("recommended") or {}).get("value")
    if not value:
        return {"ok": False, "why": "this finding has no recommended value to decline"}
    row = {"ts": now, "project": f.get("project"), "finding": finding_id, "value": value, "declined": True,
           "by": by or "orchestrator"}
    try:
        changes_path().parent.mkdir(parents=True, exist_ok=True)
        with open(changes_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError as e:
        return {"ok": False, "why": f"could not write ({e.__class__.__name__})"}
    state = load_state()
    _settle(state.get("findings") or [], changes(None, declines=True))
    save_state(state)
    return {"ok": True, "why": f"declined {(f.get('recommended') or {}).get('setting')} = {value} for {finding_id}"}


# ---- what the poll, the board and an app read -----------------------------------------------------------------
HEALTH = "health|"
ITEM = "health:"              # an answer's item for one finding: health:<finding id>


def poll_findings(state: dict | None) -> list:
    """(key, line) per finding of the last run, for the poll's wake path; a declined one wakes nobody."""
    return [(HEALTH + str(f.get("id")), "health: " + str(f.get("text") or f.get("id")))
            for f in (state or {}).get("findings") or []
            if isinstance(f, dict) and f.get("id") and not f.get("declined")]


def _current(lim: dict, setting) -> int | None:
    return {BUDGET_KEY: lim.get("budget"), ORCH_KEY: lim.get("orchestrator_budget"),
            COMPACT_KEY: lim.get("compact_at")}.get(setting)


def api(state: dict | None = None, now: float | None = None, ceiling_of=None) -> dict:
    """The health check for an app (`GET /health.json` on the board server): the board's status view in fixed,
    documented keys (docs/WHAT-NEEDS-YOU.md, "Health check JSON"). `ceiling_of(folder)` gives a project's plan
    usage ceiling in percent, or None."""
    state = load_state() if state is None else state
    if ceiling_of is None:
        def ceiling_of(folder):
            try:
                from interjector import usagewatch as UW
                return UW.ceiling_for(folder, UW.read_ceilings())
            except Exception:  # noqa: BLE001 - the usage file is optional
                return None
    found = [f for f in state.get("findings") or [] if isinstance(f, dict)]
    projects = state.get("projects") or {}
    orch = state.get("orchestrator")
    limits = {}
    for name, p in sorted(projects.items()):
        lim = p.get("limits") or {}
        limits[name] = {"handoff_budget_tokens": lim.get("budget"),
                        "orchestrator_budget_tokens": lim.get("orchestrator_budget"),
                        "compaction_window_tokens": lim.get("compact_at"),
                        "model_window_tokens": lim.get("window"),
                        "plan_usage_ceiling_pct": ceiling_of(p.get("folder")) if p.get("folder") else None,
                        "sources": {"handoff_budget": lim.get("budget_source"),
                                    "orchestrator_budget": lim.get("orchestrator_source"),
                                    "compaction_window": lim.get("compact_source")}}
    recs = []
    for f in found:
        rec = f.get("recommended") or {}
        if not rec.get("value"):
            continue
        lim = (projects.get(f.get("project")) or {}).get("limits") or {}
        recs.append({"id": f.get("id"), "project": f.get("project"), "setting": rec.get("setting"),
                     "from": _current(lim, rec.get("setting")), "to": rec.get("value"), "why": f.get("text"),
                     "declined": bool(f.get("declined")),
                     "answer": {"session": (orch or {}).get("session"), "item": f.get("item") or ITEM + f["id"],
                                "approve": "approve", "decline": "decline"}})
    perms = state.get("folder_permissions") if isinstance(state.get("folder_permissions"), dict) else None
    signin = login_view(now) or (state.get("login") if isinstance(state.get("login"), dict) else None)
    return {"schema": 1, "ran_at": state.get("ran"), "ago": when(state.get("ran"), now),
            "every_hours": state.get("every_hours"),
            "ok": bool(state.get("ran")) and not found and not (perms or {}).get("broken")
            and not (signin or {}).get("attention"),
            "folder_permissions": perms, "login": signin,
            "findings": [{"id": f.get("id"), "kind": f.get("kind"), "project": f.get("project"),
                          "session": f.get("session"), "role": f.get("role"),
                          "severity": f.get("severity") or SEVERITY.get(f.get("kind"), "warn"),
                          "text": f.get("text"), "declined": bool(f.get("declined"))} for f in found],
            "limits": limits, "recommendations": recs, "orchestrator": orch,
            "changes": [{"at": c.get("ts"), "project": c.get("project"), "setting": c.get("setting"),
                         "from": c.get("old"), "to": c.get("new"), "by": c.get("by"), "finding": c.get("finding")}
                        for c in (state.get("changes") or changes())]}


def when(t, now: float | None = None) -> str:
    if not isinstance(t, (int, float)):
        return "never"
    now = time.time() if now is None else now
    m = int(max(0, now - t) // 60)
    return f"{m} min ago" if m < 120 else f"{m // 60} h ago"


def view(state: dict | None = None, now: float | None = None) -> dict:
    """The board's status view: last run, findings, limits in force per project, recent limit changes."""
    state = load_state() if state is None else state
    projects = []
    for name, p in sorted((state.get("projects") or {}).items()):
        lim = p.get("limits") or {}
        projects.append({"project": name, "budget": lim.get("budget"), "budget_source": lim.get("budget_source"),
                         "orchestrator_budget": lim.get("orchestrator_budget"), "compact_at": lim.get("compact_at"),
                         "compact_source": lim.get("compact_source"), "window": lim.get("window"),
                         "sessions": {k: (p.get("kinds") or {}).get(k, {}).get("sessions", 0) for k in KINDS}})
    return {"ran": state.get("ran"), "ago": when(state.get("ran"), now), "every_hours": state.get("every_hours"),
            "findings": list(state.get("findings") or []), "projects": projects,
            "changes": list(state.get("changes") or changes()),
            "folder_permissions": state.get("folder_permissions"), "login": login_view(now) or state.get("login"),
            "ci_budget": state.get("ci_budget"), "notes": list(state.get("notes") or [])}


def lines(v: dict) -> list:
    """The status view as text lines (`health-check --status`, `board` in a terminal)."""
    if not v.get("ran"):
        return ["health check: no run yet"]
    n = len(v["findings"])
    out = [f"health check: last run {v['ago']}, every {v.get('every_hours') or '?'} h; "
           + (f"{n} finding{'s' if n != 1 else ''}" if n else "all healthy")]
    for f in v["findings"]:
        out.append("  - " + str(f.get("text")) + (" (declined by the owner)" if f.get("declined") else "")
                   + f"  [{f.get('id')}]")
        out += [f"      {line}" for line in block_examples(f, v.get("ran"))]
    out += [f"  note: {n}" for n in dict.fromkeys(str(x) for x in v.get("notes") or [])]
    perms =v.get("folder_permissions") if isinstance(v.get("folder_permissions"), dict) else None
    if perms:
        out.append(f"  folder permissions: {perms.get('checked', 0)} projects checked, {perms.get('broken', 0)} broken, "
                   f"{perms.get('informational', 0)} informational, {perms.get('ignored', 0)} ignored")
        out += [f"    - {f.get('text')}" for f in perms.get("findings") or []]
    signin = v.get("login") if isinstance(v.get("login"), dict) else None
    if signin:
        out.append("  " + str(signin.get("text")))
        c = (signin.get("recovery") or {}).get("counts") or {}
        if c.get("delivered") or c.get("still_signed_out"):
            out.append("    recovery: %d delivered, %d verified awake, %d with no answer yet, %d still signed out"
                       % (c.get("delivered", 0), c.get("verified_awake", 0), c.get("no_answer_yet", 0),
                          c.get("still_signed_out", 0)))
    if isinstance(v.get("ci_budget"), dict):
        import gk_cibudget as CB
        out += ["  " + line for line in CB.lines(v["ci_budget"])]
    for p in v["projects"]:
        s = p["sessions"]
        out.append(f"  {p['project']}: budget {_k(p['budget'])} ({p['budget_source']}), orchestrator "
                   f"{_k(p['orchestrator_budget'])}, compaction {_k(p['compact_at'])}, window {_k(p['window'])}; "
                   f"{s.get(ORCHESTRATOR, 0)} orchestrator, {s.get(PRIMARY, 0)} primary, {s.get(SUB, 0)} sub")
    for c in v["changes"]:
        out.append(f"  changed {time.strftime('%Y-%m-%d %H:%M', time.localtime(c.get('ts') or 0))}: "
                   f"{c.get('project')} {c.get('setting')} {c.get('old')} -> {c.get('new')} by {c.get('by')}")
    return out
