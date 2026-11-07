"""Archiving old sessions: which finished dispatch-started sessions are old enough to leave the session list.

Dispatch's board and `list` already hide a finished sub, but the session behind it stays in
`claude agents` for good, so the list grows without bound. This module decides which sessions may be
archived; dispatch.py does the removal (`claude rm`) after the grants check, and keeps a copy of the
transcript first. Nothing here deletes anything.

A session qualifies only when ALL of these hold:

  - dispatch recorded it (roles.json): one it did not start, or an owner-opened one, has no record;
  - it is a background session in the list: `claude rm` takes no other kind (a retired tab is the user's
    to close);
  - nothing runs it: no process, no status, not busy, not waiting, and the caller's liveness test agrees;
  - it finished: a sub that reported done or whose pull request merged, or a primary a handoff retired;
  - it finished at least `days` ago, read from the record's own timestamps (done, merged, stopped, retired),
    never from a file's date; a record without one is kept;
  - it left no unfinished work: the cleanup rules report no handoff and no review item for it (an
    unmerged worktree, an open pull request, a sub that stopped early).

Each row is {key, id, name, role, age_days, action, reason}; action is `archive` or `keep`. Standard library
only; nothing here raises on a missing or broken record.
"""
from __future__ import annotations

import time

from interjector import cleanup as C
from interjector import roles as R

DAY_S = 86400.0
DEFAULT_COMMAND_DAYS = 14             # the age `archive` uses when archive_after_days is 0 (off)
_STAMPS = ("done", "merged", "stopped", "retired")


def ended_at(rec: dict) -> float | None:
    """When the session finished or stopped, seconds since 1970: the latest recorded timestamp."""
    times = [R.epoch(rec.get(k)) for k in _STAMPS]
    times = [t for t in times if t is not None]
    return max(times) if times else None


def finished_record(rec: dict) -> str | None:
    """Why a record counts as finished, or None."""
    if rec.get("role") == R.SUB:
        if rec.get("done"):
            return "reported done"
        if rec.get("merged"):
            return "its pull request merged"
        return None
    if rec.get("role") == R.PRIMARY and rec.get("retired"):
        return "retired by a handoff"
    return None


def judge(key: str, rec: dict, entry, days: float, alive, now: float, leftovers=None,
          finished: bool = False) -> dict:
    """The row for one record. `alive(entry)` says whether anything runs it; `leftovers(key, rec)` returns the
    cleanup items that would remain (or None to skip that check)."""
    name = rec.get("name") or key
    row = {"key": key, "id": str((entry or {}).get("id") or (entry or {}).get("sessionId") or ""), "name": name,
           "role": rec.get("role"), "age_days": None, "action": "keep", "reason": ""}
    if rec.get("role") not in R.ROLES:
        row["reason"] = "not started by dispatch"
        return row
    if entry is None:
        row["reason"] = "not in the session list"
        return row
    if entry.get("kind") != "background":
        row["reason"] = "an interactive session: close its tab yourself"
        return row
    if alive(entry) or R._state(entry) != "ended":
        row["reason"] = "still running"
        return row
    why = finished_record(rec)
    if not why:
        row["reason"] = "not finished" if rec.get("role") == R.SUB else "a primary that was not retired"
        return row
    t = ended_at(rec)
    if t is None and not finished:
        row["reason"] = "no recorded end time"
        return row
    age = (now - t) / DAY_S if t is not None else 0.0
    row["age_days"] = round(age, 1) if t is not None else None
    if age < days and not finished:
        row["reason"] = f"{why}, but only {age:.1f} days ago (the age is {days:g})"
        return row
    left = leftovers(key, rec) if leftovers else []
    if left:
        row["reason"] = "unfinished work remains: " + "; ".join(left[:3])
        return row
    row.update(action="archive", reason=f"{why} {age:.1f} days ago" if t is not None else why)
    return row


def plan(ctx: "C.Ctx", days: float, now: float | None = None, finished: bool = False) -> list:
    """One row per recorded session, over the cleanup context's list and records. With `finished`, age does
    not matter: a sub that reported done or whose pull request merged qualifies at once (the other rules,
    including no unfinished work, still apply)."""
    now = time.time() if now is None else now

    def leftovers(key, rec):
        p = C.plan_session(ctx, key, rec, stopped=True)
        return [C.describe(i) for i in p["items"] if i.get("class") in (C.HANDOFF, C.REVIEW)]

    rows = []
    for key, rec in sorted(ctx.store.items()):
        if isinstance(rec, dict) and rec.get("role") in R.ROLES:
            rows.append(judge(key, rec, R.entry_for(ctx.entries, key, rec), days, ctx.alive, now, leftovers, finished))
    return rows


def days_setting(explicit=None) -> float:
    """The age to use: an explicit `--older-than`, else dispatch.archive_after_days, else (for the command
    only) the default. 0 from the setting means off for automatic use."""
    if explicit is not None:
        return float(explicit)
    return float(R.setting("archive_after_days")) or float(DEFAULT_COMMAND_DAYS)


def summary(rows: list, applied: bool) -> str:
    n = sum(r["action"] == "archive" for r in rows)
    done = sum(r.get("result") == "archived" for r in rows)
    failed = sum(str(r.get("result", "")).startswith("error") for r in rows)
    if applied:
        return f"{done} archived, {failed} failed, {len(rows) - n} kept."
    return f"{n} would be archived, {len(rows) - n} kept (dry run: nothing changed)."
