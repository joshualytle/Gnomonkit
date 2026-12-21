"""Close-out reviews: before a project's old sessions are archived, its primary reviews what is left.

`dispatch.py closeout` groups what dispatch knows by project: the ended, finished sessions that `archive
--finished` would take out of the session list, the sessions kept because they left work behind, the worktrees
and pull requests the cleanup rules keep or hand on, and the work already handed to a primary. Each project with
something to archive gets one note, written under dispatch/closeout/ and given to its running primary as an
interjector note. The primary replies with `closeout --reviewed`; `closeout --apply` then archives, for the
projects that replied only, the sessions their note listed (one that finished later waits for the next round).

State lives in dispatch/closeout.json, one row per project:

  {project, name, note, sent, status: delivered|pending, to, sessions: [keys], reviewed, reviewed_by,
   review_note, archived, result}

A row with `archived` set ends its round: the next run starts a new one when there is something to archive.
Nothing here stops, archives or deletes anything; dispatch.py does the archiving, behind --apply.
Standard library only.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import gk_grants as GR  # noqa: E402
import ij_store as S  # noqa: E402
from interjector import cleanup as C  # noqa: E402
from interjector import roles as R  # noqa: E402


def state_path() -> Path:
    return C.dispatch_dir() / "closeout.json"


def notes_dir() -> Path:
    return C.dispatch_dir() / "closeout"


def load() -> dict:
    data = C._read_json(state_path(), {})
    return data if isinstance(data, dict) else {}


def save(data: dict) -> bool:
    return C._write_json(state_path(), data)


def key(project) -> str:
    return GR.norm(str(project or ""))


def name(project) -> str:
    return Path(str(project or "")).name or str(project or "")


def find(state: dict, project) -> tuple:
    """(key, row) for the project `project` is in (its folder, a worktree of it, or a subfolder)."""
    k = key(project)
    if k in state:
        return k, state[k]
    for sk, row in state.items():
        if isinstance(row, dict) and R.same_project(row.get("project"), project):
            return sk, row
    return None, None


def gather(ctx, rows: list, items: list, ledger: dict) -> dict:
    """{project key: group} from archive rows (archive.plan with finished=True), the cleanup items and the
    handoff ledger. Only a project with at least one session to archive gets a group."""
    groups: dict = {}

    def group_of(project):
        if not project:
            return None
        for g in groups.values():
            if R.same_project(g["project"], project):
                return g
        return None

    for r in rows:
        if r["action"] != "archive":
            continue
        rec = ctx.store.get(r["key"]) or {}
        project = rec.get("project")
        if not project or rec.get("archived"):     # archived already: it needs no second review
            continue
            continue
        g = group_of(project)
        if g is None:
            g = groups[key(project)] = {"project": str(project), "name": name(project), "archive": [],
                                        "kept": [], "leftovers": [], "handed": []}
        g["archive"].append(r)
    for r in rows:
        if r["action"] == "keep" and r["reason"].startswith("unfinished work remains"):
            g = group_of((ctx.store.get(r["key"]) or {}).get("project"))
            if g is not None:
                g["kept"].append(r)
    for it in items:
        if it.get("class") in (C.HANDOFF, C.REVIEW, C.HANDED):
            g = group_of(it.get("project") or it.get("repo"))
            if g is not None:
                branch = f" (branch {it['branch']})" if it.get("path") and it.get("branch") else ""
                g["leftovers"].append(C.describe(it) + branch)
    for v in (ledger or {}).values():
        if isinstance(v, dict):
            g = group_of(v.get("project"))
            if g is not None:
                g["handed"].append(v)
    return groups


def note_text(g: dict, script: str) -> str:
    lines = [f"# Close-out review: {g['name']}", "",
             "Dispatch is closing out this project's old sessions. Read what follows and check nothing listed is "
             "still wanted (carry on anything that is, or ask the user about it). Then reply, from this "
             "project's folder:", "",
             f"    python \"{script}\" closeout --reviewed --note \"what you checked or carried on\"", "",
             "Nothing is archived before that reply, and only the sessions under \"To archive\" are: each leaves "
             "the session list with `claude rm`, its transcript copied to dispatch/archive/ first. Nothing else "
             "is deleted.", "", "## To archive (ended and finished)", ""]
    lines += [f"- {r['name']} ({r['id'] or r['key']}): {r['reason']}" for r in g["archive"]]
    if g["kept"]:
        lines += ["", "## Kept: they left work behind", ""]
        lines += [f"- {r['name']} ({r['id'] or r['key']}): {r['reason']}" for r in g["kept"]]
    if g["leftovers"]:
        lines += ["", "## Worktrees, branches and pull requests kept", ""]
        lines += [f"- {d}" for d in g["leftovers"]]
    if g["handed"]:
        lines += ["", "## Work handed off already", ""]
        lines += [f"- {v.get('kind')} from {v.get('from') or 'a sub'} to {v.get('to') or 'the next session'} "
                  f"({v.get('status')}, {v.get('at')}): {v.get('brief')}" for v in g["handed"]]
    return "\n".join(lines) + "\n"


def write_note(g: dict, script: str) -> Path:
    d = notes_dir()
    GR._private_dir(str(d))
    stem = re.sub(r"[^A-Za-z0-9-]+", "-", g["name"]).strip("-")[:50] or "project"
    p = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}.md"
    p.write_text(note_text(g, script), encoding="utf-8")
    return p


def deliver(ctx, project: str, note: str) -> tuple:
    """(status, to, why): the note given to the project's running primary after the message grant, else
    pending (a later `closeout` run tries again)."""
    prims = R.open_primaries(ctx.entries, ctx.store, project)
    if not prims:
        return "pending", None, "no primary of the project is running"
    p = prims[0]
    psid = str(p.get("sessionId") or p.get("id") or "")
    d = GR.authorize("message", p.get("cwd") or project, entries=ctx.entries, session=psid, target=p,
                     via="closeout")
    if not d.allowed or not psid:
        return "pending", None, "the grants refused the message: " + d.reason
    S.write_note(psid, "comment", f"Close-out review for this project: read {note}, check what it lists, then "
                 "reply with `dispatch.py closeout --reviewed` as it says. Nothing is archived before that.",
                 "closeout")
    return "delivered", p.get("name") or psid, None


def waiting(state: dict) -> list:
    """The rows whose note is out with no reply yet."""
    return [r for r in state.values() if isinstance(r, dict) and not r.get("archived") and not r.get("reviewed")]
