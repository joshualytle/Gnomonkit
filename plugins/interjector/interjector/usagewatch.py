"""The usage watch: tell each project's primary when the plan's usage nears or reaches the owner's ceiling.

Sessions can't read the plan's usage percent. The Interjector's mod records it in plan-meter.json
(hooks/gk_planmeter.py), and the owner sets ceilings on the board or in a terminal (`gnomonkit usage ceiling FOLDER|all
PERCENT`; the orchestrator may on the owner's order), kept in ~/.gnomonkit/usage-allocation.toml, which the grants guard keeps agents from editing).
A ceiling is a percent of the plan's 7-day window at which a project's work stops: one per project folder,
and `all`, which applies to every project. A project with both stops at the lower one.

Each pass (`dispatch.py usage-watch`, run by a scheduled task or by hand) reads the reading and the
ceilings, and for every project with a running primary:

- from `warn_points` (default 5) under its ceiling: a warning, "finish the current step, start no builder";
- at its ceiling: a stop order, "stop starting work, write your state, end the turn, no wake-ups".

Each message goes once per window (the 7-day window's reset) per ceiling. A stop reached with no warning
sent sends only the stop. A project with no running primary gets its message when one is running again,
within the same window. Raising a ceiling (a new value) starts its messages over.

The notes are written straight to the session's inbox: the watch asks for no message grant, because it runs
from a scheduled task with no session to ask from and its texts are fixed and triggered only by the owner's
ceilings.

It never stops, kills or resumes a session: stopping stays the session's own act, which the stop order asks
for. It uses no model. Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402
import gk_planmeter as PM  # noqa: E402

WARN_POINTS = 5.0
KIND = "seven_day"
SOURCE = "usage"            # the note's sender: ij_store labels it as the usage watch, automatic
TASK_NAME = "Gnomonkit Dispatch Usage Watch"
UNIT_NAME = "gnomonkit-dispatch-usage-watch"
PLIST_LABEL = "gnomonkit.dispatch-usage-watch"
STALE_S = 6 * 3600          # a reading older than this is reported as old (it can only be lower than the truth)
EVERY_MINUTES = 5
# What `usage-watch --install` registers, on limit-resume's timer code (limitresume.TIMER's shape).
TIMER = {"command": "usage-watch", "task": TASK_NAME, "unit": UNIT_NAME, "label": PLIST_LABEL,
         "launcher": "usage_watch_timer.py", "log": "usage-watch.log",
         "doc": "tell each project's primary when the plan's usage nears or reaches the user's ceiling",
         "description": "Messages each project's primary session when the plan usage nears or reaches the "
                        "ceilings the user set. Uses no model and stops no session.",
         "service": "Check the plan usage against the user's ceilings",
         "timer": "Check the plan usage against the user's ceilings"}


# ---- the inputs ----------------------------------------------------------------------------------
def alloc_path() -> Path:
    return Path(GR.gnomonkit_home()) / "usage-allocation.toml"


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def read_ceilings(path: Path | None = None) -> dict:
    """{"all": pct | None, "warn_points": float, "projects": [{"folder", "at"}], "problems": [...]} from the
    allocation file. A missing file is no ceilings; an unreadable or malformed one is no ceilings with a
    problem, so the watch says why it does nothing. Entries that are not valid are skipped and named."""
    out = {"all": None, "warn_points": WARN_POINTS, "projects": [], "problems": []}
    p = path or alloc_path()
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return out
    except OSError as e:
        out["problems"].append(f"{p} can't be read ({e.__class__.__name__})")
        return out
    try:
        data = GR.parse_toml(text)
    except ValueError:
        out["problems"].append(f"{p} is not valid TOML")
        return out
    table = data.get("ceilings") if isinstance(data.get("ceilings"), dict) else {}
    if _num(table.get("all")) and 0 < table["all"] <= 100:
        out["all"] = float(table["all"])
    elif "all" in table:
        out["problems"].append("ceilings.all must be a percent above 0, at most 100")
    if _num(table.get("warn_points")) and 0 <= table["warn_points"] < 100:
        out["warn_points"] = float(table["warn_points"])
    for i, c in enumerate(data.get("ceiling") if isinstance(data.get("ceiling"), list) else [], 1):
        folder = c.get("folder") if isinstance(c, dict) else None
        if not isinstance(folder, str) or not os.path.isabs(os.path.expanduser(folder)) \
                or not (_num(c.get("at")) and 0 < c["at"] <= 100):
            out["problems"].append(f"ceiling {i}: needs an absolute folder and a percent above 0, at most 100")
            continue
        out["projects"].append({"folder": folder, "at": float(c["at"])})
    return out


def ceiling_for(project: str, ceilings: dict) -> float | None:
    """The ceiling that applies to `project`: its own (the longest folder that holds it) and `all`, the lower
    of the two; None when neither is set."""
    p = GR.norm(GR.worktree_home(GR.resolve(project)))
    own = None
    best = -1
    for c in ceilings["projects"]:
        f = GR.norm(c["folder"])
        if (p == f or GR._under(p, f)) and len(f) > best:
            own, best = c["at"], len(f)
    found = [x for x in (own, ceilings["all"]) if x is not None]
    return min(found) if found else None


def reading(now: float | None = None) -> dict | None:
    """{"pct", "resets", "at", "untrusted"} of the 7-day window's live reading, or None. "untrusted" is "" or
    why the reading can't be acted on (PM.trust): then nothing warns, stops or holds on it."""
    now = time.time() if now is None else now
    r = PM.load(now=now).get(KIND)
    if not r:
        return None
    try:
        why = PM.trust(r)
    except Exception:  # noqa: BLE001 - a reading whose trust can't be judged is not acted on
        why = "its trust could not be judged"
    return {"pct": float(r["percentUsed"]), "resets": PM.epoch(r["resetsAt"]), "at": r["at"] / 1000.0,
            "untrusted": why}


def level(pct: float, ceiling: float, warn_points: float) -> str:
    """"stop" at or over the ceiling, "warn" within warn_points under it, else "ok"."""
    if pct >= ceiling:
        return "stop"
    if pct >= ceiling - warn_points:
        return "warn"
    return "ok"


# ---- the messages ------------------------------------------------------------------------------
def when(t: float) -> str:
    try:
        return time.strftime("%a %d %b %H:%M", time.localtime(t))
    except (OSError, OverflowError, ValueError):
        return "an unknown time"


def message(kind: str, pct: float, ceiling: float, resets: float) -> str:
    if kind == "warn":
        return (f"Usage watch: the plan's 7-day usage is at {pct:g}%, close to this project's ceiling of "
                f"{ceiling:g}% (the user's limit; the window resets {when(resets)}). Finish the current step and "
                "start no builder: no new sub, no spawn, no new heavy job. A stop order follows at the ceiling.")
    return (f"Usage watch: STOP ORDER. The plan's 7-day usage is at {pct:g}%, at or over this project's ceiling "
            f"of {ceiling:g}% (the user's limit; the window resets {when(resets)}). Stop starting work, write your "
            "state (a work note or a handoff, and tell your running subs to do the same), end the turn, and "
            "schedule no wake-ups. Only the owner lifts this, by raising the ceiling on the board's Usage limits form (on the phone); the orchestrator session does it on the owner's quoted order.")


# ---- state ---------------------------------------------------------------------------------------
def state_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "usage-watch.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(data: dict) -> bool:
    path = state_path()
    try:
        GR._private_dir(str(path.parent))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def sent_key(kind: str, ceiling: float, resets: float) -> str:
    return f"{kind}:{ceiling:g}:{int(resets)}"


# ---- the pass ------------------------------------------------------------------------------------
def primaries(entries, store) -> dict:
    """{project folder: [running primary entries, newest first]} for every project with a recorded primary
    that is running and not retired."""
    from interjector import roles as R
    out: dict = {}
    for e in entries or ():
        key, rec = R.record_for(store, e)
        if not rec or rec.get("role") != R.PRIMARY or rec.get("retired") or not rec.get("project"):
            continue
        if R._state(e) == "ended" or not e.get("sessionId"):
            continue
        home = next((p for p in out if R.same_project(p, rec["project"])), str(rec["project"]))
        out.setdefault(home, []).append(e)
    for v in out.values():
        v.sort(key=lambda x: x.get("startedAt") or 0, reverse=True)
    return out


def deliver(sid: str, text: str) -> str | None:
    """Queue the note in the session's inbox (delivered at its next tool boundary). Like the close-out and
    orchestrator notes, these are fixed texts the watch writes itself, triggered only by the user's ceilings
    (a file only the user changes), so no message grant is asked: the scheduled task has no session to ask
    from. None when queued, else why not."""
    import ij_store as S
    try:
        S.write_note(sid, "comment", text, SOURCE)
    except OSError as e:
        return f"the note could not be written ({e.__class__.__name__})"
    return None


def run(entries, store, dry_run: bool = False, now: float | None = None, send=None,
        ceilings: dict | None = None, meter: dict | None = None) -> dict:
    """One pass. Returns {"reading", "ceilings", "rows", "summary"}; each row is one project with a ceiling:
    {"project", "ceiling", "level", "action", "session", "reason"}. `send(sid, text)` returns None when the
    note was queued, else why not (deliver by default)."""
    now = time.time() if now is None else now
    ceilings = read_ceilings() if ceilings is None else ceilings
    meter = reading(now) if meter is None else meter
    out = {"reading": meter, "ceilings": ceilings, "rows": [], "ran": now}
    if not ceilings["projects"] and ceilings["all"] is None:
        out["summary"] = "no ceilings set" + (f" ({'; '.join(ceilings['problems'])})" if ceilings["problems"] else "")
        return out
    if meter is None:
        out["summary"] = "no plan reading (the Interjector's mod or a status line writes it)"
        return out
    if send is None:
        send = deliver
    state = load_state()
    sent = {p: [k for k in ks if _live_key(k, now)] for p, ks in (state.get("sent") or {}).items()}
    running = primaries(entries, store)
    if meter.get("untrusted"):
        return _untrusted(out, meter, running, store, sent, ceilings, send, dry_run, now)
    projects = list(running)
    for c in ceilings["projects"]:                    # a project with its own ceiling and no primary still shows
        if not any(_same(c["folder"], p) for p in projects):
            projects.append(c["folder"])
    for project in projects:
        ceiling = ceiling_for(project, ceilings)
        if ceiling is None:
            continue
        lv = level(meter["pct"], ceiling, ceilings["warn_points"])
        row = {"project": project, "ceiling": ceiling, "level": lv, "action": "none", "session": None,
               "reason": ""}
        out["rows"].append(row)
        if lv == "ok":
            continue
        pkey = GR.norm(project)
        done = sent.setdefault(pkey, [])
        key = sent_key(lv, ceiling, meter["resets"])
        if key in done:
            row["action"], row["reason"] = "sent before", "already sent in this window"
            continue
        live = running.get(project) or []
        if not live:
            row["action"], row["reason"] = "waiting", "no running primary; sent when one runs in this window"
            continue
        sid = str(live[0]["sessionId"])
        row["session"] = sid
        if dry_run:
            row["action"] = f"would send {lv}"
            continue
        why = send(sid, message(lv, meter["pct"], ceiling, meter["resets"]))
        if why:
            row["action"], row["reason"] = "refused", why.splitlines()[0][:200]
            continue
        row["action"] = f"sent {lv}"
        done.append(key)
        if lv == "stop":
            done.append(sent_key("warn", ceiling, meter["resets"]))   # past the warning: never send it after
    out["summary"] = summary(out)
    if not dry_run:
        state = {"sent": {p: ks for p, ks in sent.items() if ks}, "ran": now, "summary": out["summary"],
                 "reading": meter, "rows": out["rows"]}
        save_state(state)
    return out


ASK_KEY = "untrusted"       # the orchestrator's sent key: one question per window and kind of doubt


def untrusted_message(meter: dict) -> str:
    return (f"Usage watch: the plan meter can't be trusted: it reads {meter['pct']:g}% of the 7-day window, but "
            f"{meter['untrusted']}. No warning or stop order went to any project on it. Ask the owner what the "
            "plan's usage page shows, and act on that figure; the meter is trusted again once its readings agree.")


def _untrusted(out, meter, running, store, sent, ceilings, send, dry_run, now) -> dict:
    """An untrusted reading: no project gets a warning or stop. When the reading would have warned or stopped
    some project, the orchestrator's primary is asked, once per window and kind of doubt, to check the real
    usage with the owner; under every ceiling there is nothing to ask."""
    try:
        project = GR.orchestrator_project(store)[0]
    except Exception:  # noqa: BLE001 - no orchestrator known: the summary says so
        project = ""
    home = next((p for p in running if project and _same(p, project)), None)
    row = {"project": project or "(no orchestrator)", "ceiling": None, "level": "untrusted", "action": "none",
           "session": None, "reason": meter["untrusted"]}
    out["rows"].append(row)
    kind = "frozen" if "stayed at" in meter["untrusted"] else "disagree"
    key = f"{ASK_KEY}-{kind}:{int(meter['resets'])}"
    done = sent.setdefault(GR.norm(project) if project else "-", [])
    lines = [c["at"] for c in ceilings["projects"]] + ([ceilings["all"]] if ceilings["all"] is not None else [])
    near = any(level(meter["pct"], c, ceilings["warn_points"]) != "ok" for c in lines)
    if not near:
        row["action"], row["reason"] = "none", "under every ceiling, so nothing to ask"
    elif not project:
        row["reason"] = "no orchestrator project is known to ask"
    elif key in done:
        row["action"] = "asked before"
    elif not home:
        row["action"], row["reason"] = "waiting", "the orchestrator has no running primary"
    else:
        sid = str(running[home][0]["sessionId"])
        row["session"] = sid
        if dry_run:
            row["action"] = "would ask"
        else:
            why = send(sid, untrusted_message(meter))
            row["action"], row["reason"] = ("refused", why.splitlines()[0][:200]) if why else ("asked", row["reason"])
            if not why:
                done.append(key)
    out["summary"] = (f"7-day {meter['pct']:g}% UNTRUSTED ({meter['untrusted']}); no warning or stop sent; "
                      f"orchestrator {row['action']}")
    if not dry_run:
        save_state({"sent": {p: ks for p, ks in sent.items() if ks}, "ran": now, "summary": out["summary"],
                    "reading": meter, "rows": out["rows"]})
    return out


def hold_over_ceiling(rows: list, now: float | None = None) -> int:
    """limit-resume's rows: a candidate whose project is at or over its ceiling waits instead (its primary was
    told to stop; resuming it would undo that). Returns how many it held. Never raises."""
    try:
        ceilings, meter = read_ceilings(), reading(now)
    except Exception:  # noqa: BLE001 - limit-resume runs on whatever this can't read
        return 0
    if not meter or meter.get("untrusted"):
        return 0
    held = 0
    for row in rows:
        project = row.get("project") or row.get("folder")
        if row.get("action") != "candidate" or not project:
            continue
        c = ceiling_for(str(project), ceilings)
        if c is not None and meter["pct"] >= c:
            row.update(action="wait", reason=f"its project is at its usage ceiling ({meter['pct']:g}% of {c:g}%)")
            held += 1
    return held


def _same(a: str, b: str) -> bool:
    return GR.norm(GR.worktree_home(GR.resolve(a))) == GR.norm(GR.worktree_home(GR.resolve(b)))


def _live_key(key: str, now: float) -> bool:
    try:
        return float(key.rsplit(":", 1)[1]) > now
    except (IndexError, ValueError):
        return False


def summary(out: dict) -> str:
    m = out.get("reading")
    head = f"7-day {m['pct']:g}%" if m else "no reading"
    parts = []
    for r in out["rows"]:
        name = os.path.basename(str(r["project"]).rstrip("/\\")) or str(r["project"])
        if r["action"].startswith(("sent", "would", "refused", "waiting")):
            parts.append(f"{name} {r['action']} (ceiling {r['ceiling']:g}%)")
    over = [r for r in out["rows"] if r["level"] != "ok"]
    return head + ("; " + "; ".join(parts) if parts else f"; {len(over)} at or near a ceiling, nothing new to send"
                   if over else "; every project under its ceiling")


def status(now: float | None = None) -> dict:
    """What the board and `--status` show: the last pass, and each ceiling's level against the reading now
    (computed here, so it is current even when no pass ran)."""
    now = time.time() if now is None else now
    st = load_state()
    ceilings = read_ceilings()
    meter = reading(now)
    rows = []
    if meter and not meter.get("untrusted"):
        for c in ceilings["projects"]:
            rows.append({"project": c["folder"], "ceiling": ceiling_for(c["folder"], ceilings),
                         "level": level(meter["pct"], ceiling_for(c["folder"], ceilings), ceilings["warn_points"])})
        if ceilings["all"] is not None:
            rows.append({"project": "all", "ceiling": ceilings["all"],
                         "level": level(meter["pct"], ceilings["all"], ceilings["warn_points"])})
    return {"reading": meter, "stale": bool(meter and now - meter["at"] > STALE_S), "ceilings": ceilings,
            "levels": rows, "ran": st.get("ran"), "summary": st.get("summary") or ""}


def board_line(now: float | None = None) -> str | None:
    """One line for the board, or None when no ceiling is set."""
    s = status(now)
    c = s["ceilings"]
    if not c["projects"] and c["all"] is None:
        return None
    m = s["reading"]
    if not m:
        return "Plan usage: no reading yet; the usage watch can't act on the ceilings."
    if m.get("untrusted"):
        return (f"Plan usage: 7-day {m['pct']:g}%, UNTRUSTED ({m['untrusted']}); the usage watch sends no warning "
                "or stop on it and asks the orchestrator.")
    marks = []
    for r in s["levels"]:
        name = "all" if r["project"] == "all" else os.path.basename(str(r["project"]).rstrip("/\\"))
        marks.append(f"{name} {r['ceiling']:g}%" + ("" if r["level"] == "ok" else f" {r['level'].upper()}"))
    return (f"Plan usage: 7-day {m['pct']:g}% (resets {when(m['resets'])})" + (" (old reading)" if s["stale"] else "")
            + "; ceilings: " + ", ".join(marks))
