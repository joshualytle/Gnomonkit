"""What was accomplished, and when: the major completed things per day and project, from what is already recorded.

Sources (no second place to write things down):
  - the journal: finished tasks (`journal done`) and merged pull requests (`journal record merge`);
  - core's work summary ($GNOMONKIT_HOME/work/items.json): work items closed in the last 14 days.

"Major" is decided by rule, not by hand:
  1. a finished task or a merge that names a work item (its --ref);
  2. a closed work item, an owner step above all (the user's own page item, done);
anything else (a task or merge with no work item) is routine and counts per project and day.

The result is written to $GNOMONKIT_HOME/journal/accomplished.json whenever the journal tick runs or a task
finishes, so the board and the portal read a file and run nothing. Project names are folder names (a
repository's name for a closed item), never paths; texts are the journal's own one-liners (written by sessions
through `journal done`, scrubbed there), never prompts or transcripts.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re

from . import _common as C
from . import _journal as J

VERSION = 1
DEFAULT_DAYS = 7
MAX_DAYS = 31
TEXT_MAX = 300
_REF = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)$")


def path() -> str:
    return os.path.join(J.journal_dir(), "accomplished.json")


def _url(ref: str | None) -> str | None:
    m = _REF.match(ref or "")
    return "https://github.com/%s/issues/%s" % (m.group(1), m.group(2)) if m else None


def _pr_url(ref: str | None, n) -> str | None:
    m = _REF.match(ref or "")
    return "https://github.com/%s/pull/%d" % (m.group(1), n) if m and isinstance(n, int) else None


def _local(at) -> str:
    """An ISO time in this machine's local time with its offset (GitHub writes UTC `Z` times; the journal local
    ones), so every `at` in the file reads the same way: its date and clock time are the local ones."""
    t = J.parse_iso(at)
    return J.iso(t.astimezone()) if t else ""


def _ts(at) -> float:
    t = J.parse_iso(at)
    return t.timestamp() if t else 0.0


def _day_of(at) -> str:
    t = J.parse_iso(at)
    return t.astimezone().strftime("%Y-%m-%d") if t else ""


def _journal_items(project: str, since: str) -> list:
    """(date, item or None) per finished task and merge in the project since `since` (a date); None is routine."""
    out = []
    # The fold keeps clock times only (HH:MM); the full times come from the records: a task's from its done
    # record, so a task started one day and finished the next counts on the day it finished.
    # One day before the window is read too: a task started the evening before its first day and finished on
    # it has its start record there, and without it the fold drops the finish. The date filter below still
    # keeps only what finished inside the window.
    before = (_dt.date.fromisoformat(since) - _dt.timedelta(days=1)).isoformat()
    recs, _errs = J.load(project, before)
    done_at = {r.get("task"): r.get("at") for r in recs if r.get("event") == "done" and r.get("task")}
    f = J.fold(recs)
    for e in f["entries"]:
        if e["kind"] == "task" and e["status"] == "done" and e.get("done"):
            at = done_at.get(e.get("task")) or e.get("_at")
            text = e["done"].get("text") or e["title"]
            kind = "task"
        elif e["kind"] == "note" and re.match(r"Pull request #\d+ merged", e["title"] or ""):
            at, text, kind = e.get("_at"), e["title"], "merge"
        else:
            continue
        at = _local(at)
        date = _day_of(at) or e["_date"]
        if date < since:
            continue
        if not e.get("ref"):
            out.append((date, None))
            continue
        ref = e["ref"]
        prs = [n for n in e.get("pull_requests") or [] if isinstance(n, int)]
        out.append((date, {"at": at, "text": J._line(text, TEXT_MAX), "ref": ref, "url": _url(ref), "kind": kind,
                           "prs": [{"number": n, "url": _pr_url(ref, n)} for n in prs[:5]]}))
    return out


def _closed_items(since: str) -> list:
    """(date, project, item) per work item core's summary saw close since `since`."""
    try:
        from . import _work_source as W
        data = W.read_summaries()
    except Exception:  # noqa: BLE001 - no summary: no closed items
        return []
    out = []
    for repo, entry in (data.get("repos") or {}).items() if isinstance(data.get("repos"), dict) else ():
        if not isinstance(repo, str) or "/" not in repo or not isinstance(entry, dict):
            continue
        for c in entry.get("closed") or []:
            if not isinstance(c, dict) or not isinstance(c.get("number"), int):
                continue
            date = _day_of(c.get("closed_at"))
            if not date or date < since:
                continue
            ref = "%s#%d" % (repo, c["number"])
            owner = c.get("owner") is True
            title = J._line(c.get("title") or "", TEXT_MAX) or ref
            out.append((date, repo.rsplit("/", 1)[-1], {
                "at": _local(c.get("closed_at")), "text": ("Your step done: " if owner else "Closed: ") + title, "ref": ref,
                "url": _url(ref), "kind": "owner-step" if owner else "item-closed", "prs": []}))
    return out


def build(days: int = DEFAULT_DAYS, clock=None) -> dict:
    days = max(1, min(MAX_DAYS, int(days or DEFAULT_DAYS)))
    t = clock() if clock else J.now()
    since = (t - _dt.timedelta(days=days - 1)).strftime("%Y-%m-%d")
    per: dict = {}                    # date -> project -> {"major": [...], "routine": n, "refs": set}

    def slot(date, project):
        return per.setdefault(date, {}).setdefault(project, {"major": [], "routine": 0, "refs": {}})

    for p in J.projects():
        for date, item in _journal_items(p, since):
            s = slot(date, p)
            if item is None:
                s["routine"] += 1
            elif item["ref"] in s["refs"]:
                old = s["refs"][item["ref"]]            # one entry per work item a day: keep the newest text, all PRs
                seen = {x["number"] for x in old["prs"]}
                old["prs"] += [x for x in item["prs"] if x["number"] not in seen]
                if _ts(item["at"]) > _ts(old["at"]):
                    old.update(at=item["at"], text=item["text"])
            else:
                s["refs"][item["ref"]] = item
                s["major"].append(item)
    # A closed item a finished task already names (that day, any project) adds nothing but its kind.
    for date, project, item in _closed_items(since):
        owners = [s for s in per.get(date, {}).values() if item["ref"] in s["refs"]]
        if owners:
            if item["kind"] == "owner-step":
                owners[0]["refs"][item["ref"]]["kind"] = "owner-step"
            continue
        s = slot(date, project)
        s["refs"][item["ref"]] = item
        s["major"].append(item)
    out_days = []
    for date in sorted(per, reverse=True):
        projs = []
        for p in sorted(per[date], key=str.lower):
            s = per[date][p]
            major = sorted(s["major"], key=lambda x: _ts(x["at"]), reverse=True)
            projs.append({"project": p, "major": major, "routine": s["routine"]})
        out_days.append({"date": date, "projects": projs,
                         "major": sum(len(x["major"]) for x in projs), "routine": sum(x["routine"] for x in projs)})
    return {"version": VERSION, "generated_at": J.iso(t), "days_back": days, "days": out_days,
            "rule": "major: a finished task or merge naming a work item, or a closed work item (owner steps "
                    "marked); routine: the rest, counted"}


def write(days: int = DEFAULT_DAYS, clock=None) -> dict:
    v = build(days, clock)
    C.ensure_dir(J.journal_dir())
    C.atomic_write(path(), json.dumps(v, ensure_ascii=False, indent=1) + "\n")
    return v


def text(v: dict) -> str:
    lines = ["Accomplished, last %d day(s) (newest first):" % v.get("days_back", DEFAULT_DAYS)]
    if not v["days"]:
        return lines[0] + "\n  nothing recorded yet"
    for d in v["days"]:
        lines.append("\n%s: %d major, %d routine" % (d["date"], d["major"], d["routine"]))
        for p in d["projects"]:
            lines.append("  %s%s" % (p["project"], " (+%d routine)" % p["routine"] if p["routine"] else ""))
            for x in p["major"]:
                when = J.hhmm(x["at"])
                prs = ", ".join("#%d" % pr["number"] for pr in x["prs"])
                lines.append("    %s %s [%s%s]" % (when or "     ", x["text"], x["ref"], "; PR " + prs if prs else ""))
    return "\n".join(lines)
