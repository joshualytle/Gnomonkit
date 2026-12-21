"""What a finished work item cost, and the local ledger that keeps it after the transcripts are gone.

The cost of an item is the API-equivalent dollars (the unit the usage system calls weighted work, priced
with the effectiveness collector's table) of the assistant turns of every session that worked it,
subagents included, inside the time that session held it:

- Sessions of an item: dispatch records (roles.json) whose `work` is the item, and their descendants by
  `parent_id`; sessions whose local work record (work/sessions/<id>.json) claimed or closed it; and
  sessions a claim marker on the item names. A session that only wrote a note on the item (an
  orchestrator) adds nothing.
- Time held: from the session's claim (or its start, when dispatch started it for the item) to its close,
  release (state open or review) or hand-over of the item, or to its next claim of a different item. Claims
  and releases come from the item's own comment markers and from the `gnomonkit work` commands in the
  session's transcript, whichever says it first.
- Where a session's transcript is gone, the limit meter's samples for that session stand in (they carry
  the session id and the use per model) and the cost is marked incomplete.

The ledger is $GNOMONKIT_HOME/work/cost-ledger.jsonl: one JSON record appended per save. Reading folds the
records of one item into one: each session keeps its highest figure ever saved, so a saved cost is never
lowered, and a later save adds sessions or replaces one only with a larger, or more complete, figure. The
ledger is local and private to the user: nothing about cost is written to GitHub, whose issues may be
public. Standard library only; nothing here calls GitHub (the caller passes the issue in).
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import time

from . import _common as C
from . import _plan as P

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_usage as U  # noqa: E402

LEDGER_V = 1
IDLE_GAP_S = 15 * 60          # a pause between turns longer than this is not counted as active time
FOREVER = float("inf")

_REF = re.compile(r"""\bwork(?:\s+--?[A-Za-z-]+(?:[ =]\S+)?)*\s+(?P<verb>claim|close|state)\s+["']?(?P<ref>[^\s"']+)["']?"""
                  r"""(?:\s+["']?(?P<state>open|review|blocked)\b)?""")
_STATE_TEXT = re.compile(r"(?m)^State:\s*(open|review|blocked)\b")


# ---- paths -----------------------------------------------------------------------------------------
def ledger_path() -> str:
    return os.path.join(C.gnomonkit_home(), "work", "cost-ledger.jsonl")


def roles_path() -> str:
    return os.path.join(C.gnomonkit_home(), "dispatch", "roles.json")


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# ---- refs ------------------------------------------------------------------------------------------
_REF_SHAPES = (re.compile(r"^https?://github\.com/(?P<repo>[^/\s]+/[^/\s]+)/issues/(?P<n>\d+)"),
               re.compile(r"^(?:(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#?(?P<n>\d{1,9})$"))


def parse_ref(raw: str):
    """(repo or None, number) for a ref as typed in a command, or None."""
    for rx in _REF_SHAPES:
        m = rx.match((raw or "").strip())
        if m:
            return (m.group("repo") or None), int(m.group("n"))
    return None


def same_item(raw: str, repo: str, number: int) -> bool | None:
    """True when `raw` names the item, False when it names another, None when it is not a ref. A bare
    number is read as the item's own repository."""
    p = parse_ref(raw)
    if p is None:
        return None
    r, n = p
    return n == number and (r is None or r.lower() == repo.lower())


# ---- the sessions of an item -----------------------------------------------------------------------
def _uuidish(s: str) -> bool:
    return bool(re.match(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", s or "", re.I))


def roles_sessions(ref: str, roles: dict | None = None) -> dict:
    """{session id: "work" | "descendant"}: dispatch's sessions started for `ref` and every session they
    started in turn (by parent_id), except one started for a different item."""
    roles = _read_json(roles_path()) if roles is None else roles
    recs = {}
    for key, rec in (roles or {}).items():
        if not isinstance(rec, dict):
            continue
        sid = str(rec.get("sessionId") or ("" if str(key).startswith("name:") else key))
        if _uuidish(sid):
            recs[sid] = rec
    want = ref.lower()
    out = {sid: "work" for sid, rec in recs.items() if str(rec.get("work") or "").lower() == want}
    grew = True
    while grew:
        grew = False
        for sid, rec in recs.items():
            if sid in out:
                continue
            parent = str(rec.get("parent_id") or "")
            other = str(rec.get("work") or "")
            if parent in out and (not other or other.lower() == want):
                out[sid] = "descendant"
                grew = True
    return out


def local_sessions(repo: str, number: int) -> list:
    """Session ids whose local work record claimed or closed the item."""
    key = ("%s#%d" % (repo, number)).lower()
    out = []
    for path in glob.glob(os.path.join(C.gnomonkit_home(), "work", "sessions", "*.json")):
        d = _read_json(path)
        if not isinstance(d, dict) or not isinstance(d.get("items"), dict):
            continue
        for k, v in d["items"].items():
            if str(k).lower() == key and isinstance(v, dict) and (v.get("claimed") or v.get("closed")):
                sid = str(d.get("session_id") or "")
                if sid:
                    out.append(sid)
    return out


def markers(issue: dict) -> list:
    """[(epoch, kind, sid8, state)] from the item's comments, oldest first. state: the state a `state`
    comment set (open, review, blocked), else None."""
    from . import _work_source as W
    out = []
    for c in issue.get("comments") or []:
        if not isinstance(c, dict):
            continue
        m = W.parse_marker(c.get("body"))
        t = W.parse_time(c.get("createdAt"))
        if not m or t is None:
            continue
        st = None
        if m.get("kind") == "state":
            s = _STATE_TEXT.search(str(c.get("body") or ""))
            st = s.group(1) if s else None
        out.append((t, m.get("kind") or "", (m.get("sid") or "")[:8], st))
    out.sort(key=lambda x: x[0])
    return out


# ---- transcripts -----------------------------------------------------------------------------------
def find_transcript(sid: str, projects: str | None = None) -> str | None:
    """The main transcript of the session whose id is or starts with `sid` (8 characters at least)."""
    if len(sid or "") < 8:
        return None
    base = projects or U.claude_projects()
    try:
        dirs = [e.path for e in os.scandir(base) if e.is_dir()]
    except OSError:
        return None
    for d in dirs:
        exact = os.path.join(d, sid + ".jsonl")
        if os.path.isfile(exact):
            return exact
    for d in dirs:
        try:
            for e in os.scandir(d):
                if e.name.startswith(sid) and e.name.endswith(".jsonl") and e.is_file():
                    return e.path
        except OSError:
            continue
    return None


def transcript_files(transcript: str) -> list:
    """The session's transcript and its subagents' transcripts (the limit meter's rule)."""
    out = [transcript]
    sub = os.path.join(transcript[:-len(".jsonl")], "subagents")
    if os.path.isdir(sub):
        for root, _dirs, files in os.walk(sub):
            out.extend(os.path.join(root, f) for f in sorted(files) if f.endswith(".jsonl"))
    return out


def _commands(d: dict) -> list:
    msg = d.get("message") if isinstance(d.get("message"), dict) else {}
    out = []
    for part in msg.get("content") or []:
        if isinstance(part, dict) and part.get("type") == "tool_use" and isinstance(part.get("input"), dict):
            cmd = part["input"].get("command")
            if isinstance(cmd, str) and "work" in cmd:
                out.append(cmd)
    return out


def read_session(transcript: str) -> dict:
    """{"turns": [(epoch, model, usd)], "commands": [(epoch, verb, ref, state)], "start", "unpriced"} for a
    session's transcript and its subagents', each message id once at its largest usage."""
    best: dict = {}
    cmds: list = []
    start = None
    unpriced = 0
    eff = U._effectiveness()
    for i, path in enumerate(transcript_files(transcript)):
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        for line in data.split(b"\n"):
            t = U._turn(line)
            if t is None:
                continue
            at = U.ts_epoch(t[2])
            if at is None:
                continue
            if i == 0 and (start is None or at < start):
                start = at
            if i == 0 and b"tool_use" in line and b"work" in line:
                try:
                    for cmd in _commands(json.loads(line)):
                        for m in _REF.finditer(cmd):
                            cmds.append((at, m.group("verb"), m.group("ref"), m.group("state")))
                except ValueError:
                    pass
            inp, cw, cr, out, cw1h = t[3]
            cost = eff.turn_cost(t[4], inp, cw, cr, out, cw1h, t[5]) if inp + cw + cr + out else 0.0
            if cost is None:
                unpriced += 1
                continue
            old = best.get(t[0])
            if old is None or cost > old[2]:
                best[t[0]] = (old[0] if old else at, eff.normalise_model(t[4]) or "unknown", cost)
    cmds.sort(key=lambda x: x[0])
    return {"turns": sorted(best.values()), "commands": cmds, "start": start, "unpriced": unpriced}


# ---- time held -------------------------------------------------------------------------------------
def held(repo: str, number: int, sid: str, marks: list, commands: list, from_start: bool) -> list:
    """[(start, end)] the session held the item. `from_start`: dispatch started it for the item, so it
    holds it from its first turn. Starts: its claim markers and `work claim` commands for the item. Ends:
    its close or release (state open or review) of the item, another session's claim of it, or its own
    claim of a different item."""
    sid8 = sid[:8]
    ev = []
    for t, kind, who, st in marks:
        if who == sid8 and kind == "claim":
            ev.append((t, 1))
        elif who == sid8 and (kind == "close" or (kind == "state" and st in ("open", "review"))):
            ev.append((t, 0))
        elif who != sid8 and kind == "claim":
            ev.append((t, 0))
    for t, verb, ref, st in commands:
        mine = same_item(ref, repo, number)
        if mine is None:
            continue
        if verb == "claim":
            ev.append((t, 1 if mine else 0))
        elif mine and (verb == "close" or (verb == "state" and st in ("open", "review"))):
            ev.append((t, 0))
    ev.sort(key=lambda e: (e[0], -e[1]))
    out, holding, since = [], from_start, -FOREVER
    for t, is_start in ev:
        if is_start and not holding:
            holding, since = True, t
        elif not is_start and holding:
            out.append((since, t))
            holding = False
    if holding:
        out.append((since, FOREVER))
    return out


def _inside(t: float, spans: list) -> bool:
    return any(a <= t <= b for a, b in spans)


def active_seconds(times: list, gap: float = IDLE_GAP_S) -> float:
    times = sorted(times)
    return sum(min(b - a, gap) for a, b in zip(times, times[1:]))


def samples_use(sid: str, spans: list, samples: list | None) -> dict:
    """{model: usd} the limit meter's samples recorded for the session inside `spans`."""
    out: dict = {}
    for s in samples or []:
        if not str(s.get("sid") or "").startswith(sid) or not _inside(float(s.get("at") or 0), spans):
            continue
        for m, v in (s.get("use") or {}).items():
            if isinstance(v, (int, float)) and v > 0:
                out[m] = out.get(m, 0.0) + float(v)
    return out


def _load_samples():
    try:
        import limit_meter
        return limit_meter.load_samples()
    except Exception:  # noqa: BLE001 - samples are only a stand-in for a lost transcript
        return []


def session_cost(repo: str, number: int, sid: str, marks: list, from_start: bool, projects: str | None,
                 samples) -> dict:
    """One session's part of the item: {"usd", "by_model", "turns", "active_s", "source", "spans"}.
    source: transcript, samples (the transcript is gone; the limit meter's record) or missing."""
    path = find_transcript(sid, projects)
    if path:
        s = read_session(path)
        spans = held(repo, number, sid, marks, s["commands"], from_start)
        turns = [x for x in s["turns"] if _inside(x[0], spans)]
        by: dict = {}
        for _at, model, usd in turns:
            by[model] = by.get(model, 0.0) + usd
        return {"usd": round(sum(by.values()), 6), "by_model": {k: round(v, 6) for k, v in sorted(by.items())},
                "turns": len(turns), "active_s": round(active_seconds([x[0] for x in turns])),
                "source": "transcript", "held": bool(spans)}
    spans = held(repo, number, sid, marks, [], from_start)
    use = samples_use(sid, spans, samples() if callable(samples) else samples) if spans else {}
    return {"usd": round(sum(use.values()), 6), "by_model": {k: round(v, 6) for k, v in sorted(use.items())},
            "turns": 0, "active_s": 0, "source": "samples" if use else "missing", "held": bool(spans)}


# ---- the item --------------------------------------------------------------------------------------
def _labels(issue: dict) -> list:
    out = []
    for lab in issue.get("labels") or []:
        name = lab.get("name") if isinstance(lab, dict) else lab
        if isinstance(name, str) and not name.startswith("gk:"):
            out.append(name)
    return sorted(out)


def _milestone(issue: dict):
    ms = issue.get("milestone")
    return ms.get("title") if isinstance(ms, dict) and ms.get("title") else None


def item_cost(repo: str, issue: dict, roles: dict | None = None, projects: str | None = None,
              samples=None) -> dict:
    """The ledger record for one item, measured now (see the module docstring)."""
    number = int(issue["number"])
    ref = "%s#%d" % (repo, number)
    marks = markers(issue)
    by_roles = roles_sessions(ref, roles)
    sids: dict = {}
    for sid, why in by_roles.items():
        sids[sid] = why
    for sid in local_sessions(repo, number):
        sids.setdefault(sid, "claimed")
    for _t, kind, who, _st in marks:
        if kind == "claim" and who and not any(s.startswith(who) for s in sids):
            sids[who] = "claimed"
    if samples is None:
        cache: list = []

        def samples():  # loaded once, and only when a transcript is gone
            if not cache:
                cache.append(_load_samples())
            return cache[0]
    sessions = {}
    for sid, why in sorted(sids.items()):
        row = session_cost(repo, number, sid, marks, why in ("work", "descendant"), projects, samples)
        if row["source"] == "transcript" and not row["held"] and why == "claimed":
            continue        # its transcript is here and it never held the item: nothing to count
        row.pop("held", None)
        row["why"] = why
        sessions[sid] = row
    return finish({"v": LEDGER_V, "ref": ref, "repo": repo, "number": number,
                   "title": str(issue.get("title") or "")[:200], "milestone": _milestone(issue),
                   "labels": _labels(issue), "size": P.item_size(issue.get("body")),
                   "created": issue.get("createdAt"), "closed": issue.get("closedAt"),
                   "state": "closed" if str(issue.get("state") or "").upper() == "CLOSED" else "open",
                   "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "sessions": sessions})


def finish(rec: dict) -> dict:
    """Fill the totals of a record from its sessions."""
    by: dict = {}
    for s in rec["sessions"].values():
        for m, v in (s.get("by_model") or {}).items():
            by[m] = by.get(m, 0.0) + float(v)
    rec["by_model"] = {k: round(v, 6) for k, v in sorted(by.items())}
    rec["usd"] = round(sum(by.values()), 6)
    rec["turns"] = sum(int(s.get("turns") or 0) for s in rec["sessions"].values())
    rec["active_hours"] = round(sum(float(s.get("active_s") or 0) for s in rec["sessions"].values()) / 3600, 2)
    rec["complete"] = bool(rec["sessions"]) and all(s.get("source") == "transcript"
                                                    for s in rec["sessions"].values())
    return rec


# ---- the ledger ------------------------------------------------------------------------------------
_RANK = {"transcript": 2, "samples": 1, "missing": 0}


def _better(new: dict, old: dict) -> bool:
    """A session's new figure replaces its saved one only when larger, or as large and more complete."""
    a, b = float(new.get("usd") or 0), float(old.get("usd") or 0)
    if a != b:
        return a > b
    return _RANK.get(new.get("source"), 0) > _RANK.get(old.get("source"), 0)


def merge(old: dict | None, new: dict) -> dict:
    """`new` over `old` for one item: the item's fields from the newer, each session's best figure."""
    if not old:
        return finish(dict(new, sessions=dict(new.get("sessions") or {})))
    sessions = dict(old.get("sessions") or {})
    for sid, row in (new.get("sessions") or {}).items():
        if sid not in sessions or _better(row, sessions[sid]):
            sessions[sid] = row
    out = dict(old)
    for k, v in new.items():
        if k != "sessions" and v not in (None, [], ""):
            out[k] = v
    out["sessions"] = sessions
    return finish(out)


def read_ledger(path: str | None = None) -> dict:
    """{ref (lower case): folded record}. Bad lines are skipped."""
    out: dict = {}
    try:
        with open(path or ledger_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("v") != LEDGER_V or not isinstance(rec.get("ref"), str) \
                        or not isinstance(rec.get("sessions"), dict):
                    continue
                key = rec["ref"].lower()
                out[key] = merge(out.get(key), rec)
    except OSError:
        pass
    return out


def save(rec: dict, path: str | None = None) -> dict:
    """Append `rec` to the ledger and return the item's folded record. A record with no session is not
    written (there is nothing to keep)."""
    path = path or ledger_path()
    old = read_ledger(path).get(rec["ref"].lower())
    folded = merge(old, rec)
    if not rec.get("sessions"):
        return folded
    if old and folded["sessions"] == old["sessions"] \
            and all(folded.get(k) == old.get(k) for k in ("closed", "state", "size", "milestone", "labels")):
        return old          # nothing new: the ledger is not grown
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return folded


def usd_text(v) -> str:
    v = float(v or 0)
    return "$%.2f" % v if v < 100 else "$%.0f" % v
