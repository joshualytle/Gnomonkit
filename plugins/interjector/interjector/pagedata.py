"""The owner's items as data that each project's sessions own and keep current (docs/WHAT-NEEDS-YOU.md).

The owner page ("What needs you") used to be one hand-edited HTML file with one writer, the orchestrator, which
learnt of every change secondhand; its summary was hand-written prose with a date in it. Here:

- every item belongs to one project and lives in that project's file, $GNOMONKIT_HOME/owner-items/<project>.json
  (the project's folder name, a worktree counting as its repository). Only that project's sessions write it
  (`dispatch.py items ...`); they back it with a work item, set its priority and keep it confirmed;
- a dashboard reads every project's items as needs_you() (board.json `needs_you`); render() makes a static export
  with a generated summary (the import's proof, and a page that needs no server); the settings and the fixed blocks
  are in <page folder>/page.json;
- an answer the owner gives goes to the item's project's session in the owner's words; the item then leaves their list and
  shows as answered (the owner's words and the time) until the owning session closes it.

An item:

    id        the section id and the answer store's document id. Unique across every project and never reused for
              different content: new answer options mean a new id (rewrite()), so an old answer never settles a new
              question.
    number    the number the owner sees ("item 12"); title; project (set from the file it lives in); ref (owner/name#N)
    group     broken | blocks | wanted | optional      rank  order within the project and group (1 first)
    why       one line: why now (priority's reason)    where phone | pc     focus  shown in the page's focus list
    meta      the line under the title (HTML; empty = made from where, project and why)
    body      HTML; steps: a numbered list of short texts; options: the answer buttons; owner: the session to answer
    added, updated, confirmed    ISO times; `confirmed` is when the owning session last said the item is current
    answer    {verdict, note, at, routed_to, routed_at}: the owner's answer. Without routed_to it reached no session
              yet and stays on the page, marked; with it the item is off the owner's lists until the session closes it.
    closed    {at, verdict, note, by, via}: finished; kept for the summary's "finished recently", never rendered

Checks (checks()): a stored answer no session took, an answer a session has not acted on for confirm_days, a closed
or merged work item, an item not confirmed for confirm_days (told to the owning session: confirm, update or close),
past stale_days the page says "not confirmed since <date>", and a project with no running session is marked.

Standard library only; no network and no model call (the caller reads work item states, sessions and publishes).
"""
from __future__ import annotations

import contextlib
import hashlib
import html
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

GROUPS = ("broken", "blocks", "wanted", "optional")
GROUP_LABEL = {"broken": "Broken", "blocks": "Blocks work", "wanted": "Wanted", "optional": "Optional"}
GROUP_HEADING = {"broken": "Broken", "blocks": "Blocks work", "wanted": "Wanted",
                 "optional": "Optional, when you have time"}
WHERE = ("phone", "pc")
WHERE_LABEL = {"phone": "phone", "pc": "at the computer"}
DAY = 86400.0
NEW_WITHIN_S = DAY
FINISHED_WITHIN_S = 3 * DAY
FIRST_MAX = 6
SUMMARY_MAX = 12
DEFAULT_RANK = 100
MAX_VERDICT = 500           # the owner's answer, and the note with it: refused over these, never cut (boardserver)
MAX_NOTE = 4000
TEMPLATE = Path(__file__).with_name("ownerpage_template.html")
_STAMP = "\x00RENDERED\x00"

DEFAULT_PAGE = {
    "title": "What needs you",
    "heading": "What needs you",
    "intro": "Every item that needs your answer or your hands, with its full content and its own answer buttons. "
             "Each project's sessions keep their own items current and set their priority.",
    "focus_title": "",
    "focus_note": "",
    "focus_projects": [],
    "phone_note": "Everything here can be answered from the phone.",
    "pc_note": "Each needs the computer.",
    "footer": ("Tap one option under each item; the note box takes anything else. Your answer goes to the project's "
               "session in your words, and the item leaves these lists at once."),
    "confirm_days": 3,
    "stale_days": 7,
}

_PC_TEXT = re.compile(r"\.(?:ps1|cmd|bat)\b|\bPowerShell\b|double-click|administrator window|in a terminal", re.I)
_REF = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+$")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class PageError(ValueError):
    """A data edit that cannot be made (an unknown id, a reused id, a bad value, another project's item)."""


# ---- time --------------------------------------------------------------------------------------------------
def iso(now: float) -> str:
    return datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")


def epoch(stamp) -> float:
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def shown(stamp) -> str:
    """'19 Dec 15:20' in local time, '' for no time."""
    t = epoch(stamp)
    return time.strftime("%d %b %H:%M", time.localtime(t)).lstrip("0") if t else ""


# ---- files -------------------------------------------------------------------------------------------------
def home() -> Path:
    return Path(os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit"))


def items_dir(base=None) -> Path:
    return Path(base) if base else home() / "owner-items"


def project_file(project: str, base=None) -> Path:
    if not _PROJECT.fullmatch(str(project or "")) or str(project).lower() == "page":
        raise PageError(f"not a project folder name: {project!r}" + (" (reserved for the page's settings)"
                                                                     if str(project).lower() == "page" else ""))
    return items_dir(base) / f"{project}.json"


def page_file(page_path) -> Path:
    return Path(page_path).with_name("page.json")


def _read(path: Path):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:          # ValueError: bytes that are not UTF-8
        raise PageError(f"{path} cannot be read ({e.__class__.__name__})") from None
    try:
        return json.loads(raw)
    except ValueError as e:
        raise PageError(f"{path} is not valid JSON ({e})") from None


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


FORMAT = 1
LOCK_WAIT_S = 15.0
LOCK_STALE_S = 120.0
PERMISSION_TRIES = 20      # passes of 0.05 s: a lock file being deleted clears well within this


@contextlib.contextmanager
def locked(project: str, base=None, wait_s: float = LOCK_WAIT_S):
    """Hold the project's item file for one read-modify-write: every writer takes it, so no edit is lost to another
    writer's older copy. The lock file holds a token of its holder, who removes it only while it still holds that
    token. A lock older than LOCK_STALE_S (a writer that died) is taken over: renamed aside, then checked to be the
    stale one (a fresh lock renamed by mistake goes back). Every pass waits and checks the deadline; a permission
    error with no lock file there is the folder's, said at once."""
    path = project_file(project, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(f".{path.stem}.lock")
    token = f"{os.getpid()}.{threading.get_ident()}.{time.time_ns()}"
    deadline = time.time() + wait_s
    refused = 0                         # PermissionError passes in a row with no lock file seen
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, token.encode())
            os.close(fd)
            break
        except (FileExistsError, PermissionError) as e:  # Windows: PermissionError while the file is being deleted
            if isinstance(e, PermissionError):
                try:
                    there = os.path.exists(lock)
                except OSError:             # the check itself can fail on a file being deleted: busy, not refused
                    there = True
                refused = 0 if there else refused + 1
                # a lock being deleted gives PermissionError and is gone a moment later; only a lasting one is the
                # folder's own (PERMISSION_TRIES passes, about a second)
                if refused >= PERMISSION_TRIES:
                    raise PageError(f"{project}'s items cannot be locked ({e.__class__.__name__}: {e})") from None
            else:
                refused = 0
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    aside = lock.with_name(f"{lock.name}.{token}.stale")
                    os.rename(lock, aside)               # one waiter wins; the other's rename finds nothing
                    if time.time() - aside.stat().st_mtime > LOCK_STALE_S:
                        os.unlink(aside)
                        continue
                    try:                                 # another waiter had already taken it: give it back
                        os.rename(aside, lock)
                    except OSError:
                        os.unlink(aside)
            except OSError:
                pass
        if time.time() >= deadline:
            raise PageError(f"{project}'s items are being changed by another writer; try again")
        time.sleep(0.05)
    try:
        yield path
    finally:
        try:
            if lock.read_text(encoding="utf-8") == token:
                lock.unlink()
        except OSError:
            pass


def edit_project(project: str, fn, base=None):
    """Run fn(items) on the project's items under its lock and save them; fn's result. Nothing is saved when fn
    raises."""
    with locked(project, base):
        items = load_project(project, base)
        out = fn(items)
        save_project(project, items, base)
        return out


def project_name(project: str, base=None) -> str:
    """The spelling of an existing item file for `project` (case ignored: one file on Windows), else `project`."""
    want = str(project or "").lower()
    return next((p for p in projects(base) if p.lower() == want), project)


def load_project(project: str, base=None) -> list:
    """The project's items (empty when it has none). A broken file, or one written in a newer format, raises
    PageError: never read as empty, never rewritten in an older format."""
    path = project_file(project, base)
    raw = _read(path)
    if raw is None:
        return []
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise PageError(f"{path} has no items list of objects")
    if isinstance(raw.get("version"), int) and raw["version"] > FORMAT:
        raise PageError(f"{path} is in a newer format ({raw['version']}); update the plugin before changing it")
    for it in items:
        it["project"] = project
    return items


def save_project(project: str, items: list, base=None) -> None:
    for it in items:
        it["project"] = project
    _write(project_file(project, base), {"version": FORMAT, "project": project, "items": items})


def projects(base=None) -> list:
    d = items_dir(base)
    try:
        # page.json is the page's settings, never a project (a trial run can leave one in an items folder)
        return sorted(p.stem for p in d.glob("*.json") if _PROJECT.fullmatch(p.stem) and p.stem.lower() != "page")
    except OSError:
        return []


def load_all(base=None) -> list:
    out = []
    for p in projects(base):
        out += load_project(p, base)
    return out


def load_all_safe(base=None) -> tuple:
    """(every readable project's items, ["<file>: why"] for each that could not be read)."""
    out, errors = [], []
    for p in projects(base):
        try:
            out += load_project(p, base)
        except PageError as e:
            errors.append(str(e))
    return out, errors


def load_page(page_path) -> dict:
    """{"page": settings, "blocks": [...]}, defaults filled in."""
    raw = _read(page_file(page_path)) or {}
    if not isinstance(raw, dict):
        raise PageError(f"{page_file(page_path)} is not a settings object")
    return {"page": {**DEFAULT_PAGE, **(raw.get("page") or {})}, "blocks": list(raw.get("blocks") or [])}


def save_page(page_path, cfg: dict) -> None:
    _write(page_file(page_path), {"version": 1, "page": cfg.get("page") or {}, "blocks": cfg.get("blocks") or []})


def has_data(page_path, base=None) -> bool:
    """Whether the page is made from data (page.json or any project file exists)."""
    return page_file(page_path).is_file() or bool(projects(base))


# ---- data edits (on one project's list; ids checked against every project) ------------------------------
def find(items: list, sid: str) -> dict | None:
    return next((i for i in items if str(i.get("id")) == str(sid)), None)


def is_open(item: dict) -> bool:
    return not item.get("closed")


def waiting_on_owner(item: dict) -> bool:
    """Open and not answered-and-routed: what the owner still has to do."""
    return is_open(item) and not (item.get("answer") or {}).get("routed_to")


def next_number(all_items: list) -> int:
    nums = [int(i["number"]) for i in all_items if str(i.get("number") or "").isdigit()]
    return (max(nums) if nums else 0) + 1


def _clean(item: dict) -> dict:
    sid = str(item.get("id") or "").strip()
    if not _ID.fullmatch(sid):
        raise PageError(f"an item id must be letters, digits, '-', '_', '.', ':' (got {sid!r})")
    item["id"] = sid
    if item.get("group") not in GROUPS:
        raise PageError(f"{sid}: group must be one of {', '.join(GROUPS)}")
    if item.get("where") not in WHERE:
        raise PageError(f"{sid}: where must be phone or pc")
    item["title"] = " ".join(str(item.get("title") or "").split())       # one line: it heads messages too
    if not item["title"]:
        raise PageError(f"{sid}: an item needs a title")
    opts = [" ".join(str(o).split()) for o in item.get("options") or [] if str(o).strip()]
    if any("|" in o for o in opts):
        raise PageError(f"{sid}: an answer option cannot contain '|'")
    item["options"] = opts
    item["steps"] = [str(s).strip() for s in item.get("steps") or [] if str(s).strip()]
    for k in ("number", "rank"):
        if item.get(k) not in (None, ""):
            try:
                item[k] = int(item[k])
            except (TypeError, ValueError):
                raise PageError(f"{sid}: {k} must be a whole number") from None
    item["ref"] = str(item.get("ref") or "").strip()
    item["why"] = " ".join(str(item.get("why") or "").split())
    item["owner"] = " ".join(str(item.get("owner") or "").split())
    return item


def _number_free(item: dict, all_items: list, items: list) -> None:
    n = item.get("number")
    if n in (None, ""):
        return
    for other in list(all_items) + list(items):
        if other is not item and other.get("id") != item["id"] and other.get("number") == n and is_open(other):
            raise PageError(f"{item['id']}: number {n} is {other.get('id')}'s (numbers are unique across projects)")


def add(items: list, all_items: list, item: dict, now: float) -> dict:
    """Add one item to a project's list. An id held by any project, closed items included, is refused, and so is a
    number another item holds."""
    item = dict(item)
    item.setdefault("group", "wanted")
    item.setdefault("where", "phone")
    item.setdefault("rank", DEFAULT_RANK)
    _clean(item)
    if find(all_items, item["id"]) is not None or find(items, item["id"]) is not None:
        raise PageError(f"{item['id']} is already used (closed items keep their id): use a new id")
    if item.get("number") in (None, ""):
        item["number"] = next_number(all_items + items)
    _number_free(item, all_items, items)
    item["added"] = item.get("added") or iso(now)
    item["confirmed"] = iso(now)
    items.append(item)
    return item


EDITABLE = ("number", "title", "group", "rank", "why", "where", "focus", "meta", "body", "steps", "options",
            "owner", "ref", "phone_ok")
QUESTION = ("title", "body", "steps", "options")       # what the owner answered: fixed once the owner has answered


def update(items: list, sid: str, changes: dict, now: float, all_items=()) -> dict:
    """Change an open item in place (the same question). New answer options are a new question: rewrite(). Once the
    owner has answered, the question itself (title, body, steps, options) no longer changes."""
    item = find(items, sid)
    if item is None or not is_open(item):
        raise PageError(f"no open item {sid} in this project")
    bad = [k for k in changes if k not in EDITABLE]
    if bad:
        raise PageError(f"cannot change {', '.join(bad)}")
    if "options" in changes and [" ".join(str(o).split()) for o in changes["options"] or [] if str(o).strip()] \
            != list(item.get("options") or []):
        raise PageError(f"{sid}: new answer options make a new question: use rewrite (a new id)")
    if (item.get("answer") or {}).get("verdict") and any(k in changes for k in QUESTION if k != "options"):
        raise PageError(f"{sid}: the owner has answered it; the question stays as the owner saw it (rewrite asks anew)")
    new = {**item, **changes}
    _clean(new)
    if "number" in changes:
        _number_free(new, all_items, [i for i in items if i is not item])
    new["updated"] = new["confirmed"] = iso(now)
    item.clear()
    item.update(new)
    return item


def confirm(items: list, sid: str, now: float) -> dict:
    item = find(items, sid)
    if item is None or not is_open(item):
        raise PageError(f"no open item {sid} in this project")
    item["confirmed"] = iso(now)
    return item


def rewrite(items: list, all_items: list, sid: str, changes: dict, now: float, new_id: str = "") -> dict:
    """Replace an open item with a new one under a new id (default: the id with -r2, -r3 ...); the old one is
    closed as replaced."""
    old = find(items, sid)
    if old is None or not is_open(old):
        raise PageError(f"no open item {sid} in this project")
    if not new_id:
        base = re.sub(r"-r\d+$", "", sid)
        n = 2
        while find(all_items, f"{base}-r{n}") is not None or find(items, f"{base}-r{n}") is not None:
            n += 1
        new_id = f"{base}-r{n}"
    fresh = {k: v for k, v in old.items() if k in EDITABLE}
    fresh.update(changes)
    fresh["id"] = new_id
    old["closed"] = {"at": iso(now), "verdict": "", "note": f"replaced by {new_id}", "by": "", "via": "rewrite"}
    try:                            # closed first: the new question keeps the number the owner knows
        return add(items, all_items, fresh, now)
    except PageError:
        old.pop("closed", None)
        raise


def close(items: list, sid: str, now: float, note: str = "", by: str = "", via: str = "session") -> dict:
    """Close an item: done, or no longer needed. The owner's answer, when there was one, is kept with it."""
    item = find(items, sid)
    if item is None or not is_open(item):
        raise PageError(f"no open item {sid} in this project")
    a = item.get("answer") or {}
    item["closed"] = {"at": iso(now), "verdict": str(a.get("verdict") or ""), "note": str(note or ""),
                      "answer_note": str(a.get("note") or ""), "by": str(by or ""), "via": via}
    return item


def record_answer(items: list, sid: str, verdict: str, note: str, at: str = "", routed_to: str = "",
                  now: float | None = None, via: str = "") -> bool:
    """The owner's answer on an open item, in the owner's words exactly as given: routed (off their list, the session acts and
    closes it) or held (stays on the list, marked). `via`: how it arrived (board, terminal, page, chat). False: no
    open item."""
    item = find(items, sid)
    if item is None or not is_open(item):
        return False
    a = {"verdict": str(verdict or ""), "note": str(note or ""), "at": str(at or (iso(now) if now else ""))}
    if via:
        a["via"] = str(via)
    if routed_to:
        a.update(routed_to=str(routed_to), routed_at=iso(now if now is not None else time.time()))
    item["answer"] = a
    return True


def _same_words(a: dict, verdict, note) -> bool:
    return verdict is None or (a.get("verdict") == verdict and (a.get("note") or "") == (note or ""))


def mark_routed(items: list, sid: str, routed_to: str, now: float, fallback: bool = False, verdict=None,
                note=None) -> bool:
    """The held answer on `sid` reached `routed_to` (`fallback`: the orchestrator, because no session of the item's
    project ran). With `verdict`/`note`: only while the answer still holds those words (a newer answer given while
    this one was being delivered is not marked by it)."""
    item = find(items, sid)
    if item is None or not is_open(item) or not (item.get("answer") or {}).get("verdict") \
            or not _same_words(item["answer"], verdict, note):
        return False
    item["answer"].pop("sending_at", None)
    item["answer"].update(routed_to=str(routed_to), routed_at=iso(now))
    if fallback:
        item["answer"]["fallback"] = True
    return True


SENDING_HOLD_S = 120.0      # an answer being delivered counts as sent this long, so a second tap does not send it too


def claim_sending(items: list, sid: str, verdict: str, note: str, now: float) -> str:
    """Under the project's lock, before delivering: "already" when these words were routed, or are being delivered
    by another run right now; else "claim" (marked as being sent). Different words are a new answer: "claim"."""
    item = find(items, sid)
    a = (item or {}).get("answer") or {}
    same = a.get("verdict") == verdict and (a.get("note") or "") == (note or "")
    if same and (a.get("routed_to") or now - float(a.get("sending_at") or 0) < SENDING_HOLD_S):
        return "already"
    return "claim"


def release_sending(items: list, sid: str, verdict=None, note=None) -> bool:
    """A delivery that did not happen: the answer stays held, open to the next try (another run's claim on newer
    words is left alone)."""
    item = find(items, sid)
    if item is None or not isinstance(item.get("answer"), dict) or not _same_words(item["answer"], verdict, note):
        return False
    item["answer"].pop("sending_at", None)
    return True


def project_of_item(sid: str, base=None) -> str | None:
    """The project whose file holds item `sid` (a file that cannot be read is skipped), or None."""
    for p in projects(base):
        try:
            if find(load_project(p, base), sid) is not None:
                return p
        except PageError:
            continue
    return None


# ---- text to HTML (for items added by command) ------------------------------------------------------------
def inline(text: str) -> str:
    """Escape, then **bold**, `code` and [text](https://link)."""
    s = html.escape(str(text or ""), quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s\"<>]+)\)", r'<a href="\2">\1</a>', s)


def text_html(text: str) -> str:
    """Paragraphs (blank-line separated) of inline text."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", str(text or "")) if p.strip()]
    return "\n".join(f"    <p>{inline(' '.join(p.split()))}</p>" for p in paras)


# ---- placing, priority and checks --------------------------------------------------------------------------
def list_of(item: dict, page: dict) -> str:
    if page.get("focus_title") and (item.get("focus") or str(item.get("project") or "").lower()
                                    in {str(p).lower() for p in page.get("focus_projects") or []}):
        return "focus"
    return "pc" if item.get("where") == "pc" else "phone"


def priority_key(item: dict):
    """Broken first, then the owning session's rank, then the project, then the order it was added."""
    g = GROUPS.index(item["group"]) if item.get("group") in GROUPS else len(GROUPS)
    r = item.get("rank") if isinstance(item.get("rank"), int) else DEFAULT_RANK
    return (g, r, str(item.get("project") or "").lower(), epoch(item.get("added")), str(item.get("id")))


def now_list(items: list, limit: int = 10) -> list:
    """What needs the owner now across projects: broken and blocking items first by the sessions' own priorities,
    then the rest; answered items are not the owner's any more."""
    return sorted([i for i in items if waiting_on_owner(i)], key=priority_key)[:limit]


def looks_pc(item: dict) -> bool:
    text = " ".join([str(item.get("meta") or ""), str(item.get("body") or ""), *map(str, item.get("steps") or [])])
    return bool(_PC_TEXT.search(html.unescape(re.sub(r"<[^>]+>", " ", text))))


def checks(items: list, page: dict, now: float, answers: dict | None = None, ref_states: dict | None = None,
           live_projects=None) -> dict:
    """{"flags": {id: [texts shown on the item]}, "tell": {project: [(id, why)]} for the owning session,
    "orchestrator": [texts] (an answer nobody took), "warnings": [texts]}.

    answers: {section id: {verdict, note, at}} the store's answers the drain last read; ref_states: {ref: state}
    as `page check` saved them; live_projects: the projects with a running session (None: not known)."""
    answers, ref_states = answers or {}, ref_states or {}
    confirm_s = float(page.get("confirm_days") or 3) * DAY
    stale_s = float(page.get("stale_days") or 7) * DAY
    flags, tell, orch, warnings = {}, {}, [], []
    live = {str(p).lower() for p in live_projects} if live_projects is not None else None
    for it in items:
        if not is_open(it):
            continue
        sid, proj, f = str(it.get("id")), str(it.get("project") or ""), []
        own = tell.setdefault(proj, [])
        a = it.get("answer") or {}
        if not a.get("verdict") and str((answers.get(sid) or {}).get("verdict") or "").strip():
            a = answers[sid]
        if str(a.get("verdict") or "").strip() and not a.get("routed_to"):
            when = shown(a.get("at"))
            f.append(f"You answered \u201c{a['verdict']}\u201d" + (f" on {when}" if when else "")
                     + "; it has not reached a session yet.")
            orch.append(f"{sid} ({proj}): answered \u201c{a['verdict']}\u201d but no session has it")
        if a.get("routed_to") and now - epoch(a.get("routed_at")) > confirm_s:
            own.append((sid, f"the owner answered \u201c{a.get('verdict')}\u201d on {shown(a.get('at'))}; act on it "
                             "and close the item"))
        st = str(ref_states.get(it.get("ref") or "") or "").upper()
        if it.get("ref") and ref_finished(st):
            f.append(f"Its work item {it['ref']} is {state_words(st)}: is this still needed?")
            own.append((sid, f"its work item {it['ref']} is {state_words(st)}: close the item or say why it stays"))
        age = now - epoch(it.get("confirmed") or it.get("updated") or it.get("added"))
        if waiting_on_owner(it) and age > confirm_s:
            own.append((sid, f"not confirmed since {shown(it.get('confirmed') or it.get('added')) or 'it was added'}: "
                             "confirm, update or close it"))
            if age > stale_s:
                f.append(f"Not confirmed by its session since "
                         f"{shown(it.get('confirmed') or it.get('added')) or 'it was added'}: it may be out of date.")
        if live is not None and proj.lower() not in live and waiting_on_owner(it):
            f.append(f"No session is running for {proj}: nobody is keeping this item current.")
        if it.get("where") == "phone" and not it.get("phone_ok") and looks_pc(it):
            warnings.append(f"{sid} ({proj}): marked phone but its text reads like a computer step (a script, "
                            "PowerShell, an administrator window): set where pc, or phone_ok if a session runs it")
        if f:
            flags[sid] = f
    seen = {}
    for it in items:
        seen[str(it.get("id"))] = seen.get(str(it.get("id")), 0) + 1
    warnings += [f"{sid}: the id is used {n} times" for sid, n in seen.items() if n > 1]
    return {"flags": flags, "tell": {p: v for p, v in tell.items() if v}, "orchestrator": orch,
            "warnings": warnings}


# ---- rendering ---------------------------------------------------------------------------------------------
def _e(s) -> str:
    return html.escape(str(s or ""), quote=True)


def _title(item: dict) -> str:
    n = item.get("number")
    return (f"{n}. " if n not in (None, "") else "") + str(item.get("title") or "")


def _meta(item: dict) -> str:
    label = GROUP_LABEL.get(item.get("group"), "")
    rest = str(item.get("meta") or "").strip()
    if not rest:
        bits = [WHERE_LABEL.get(item.get("where"), "")]
        if item.get("project"):
            bits.append("project " + _e(item["project"]))
        rest = " &middot; ".join(b for b in bits if b)
    why = f" &middot; why now: {_e(item['why'])}" if item.get("why") else ""
    return f"<strong>{label}</strong>" + (f" &middot; {rest}" if rest else "") + why


def _ref_link(ref: str) -> str:
    if not _REF.match(ref or ""):
        return _e(ref)
    repo, num = ref.split("#")
    return f'<a href="https://github.com/{_e(repo)}/issues/{_e(num)}">{_e(ref)}</a>'


def render_item(item: dict, flags=()) -> str:
    out = [f'  <section id="{_e(item["id"])}" data-ask="{_e("|".join(item.get("options") or []))}">',
           f"    <h2>{_e(_title(item))}</h2>",
           f'    <p class="meta">{_meta(item)}</p>']
    out += [f'    <p class="flag">{_e(f)}</p>' for f in flags]
    body = str(item.get("body") or "").rstrip()
    if body.strip():
        out.append(body if body.startswith(" ") else "    " + body)
    if item.get("steps"):
        out.append("    <ol>")
        out += [f"      <li>{inline(s)}</li>" for s in item["steps"]]
        out.append("    </ol>")
    if item.get("ref") and not item.get("meta"):
        out.append(f'    <p class="meta">Work item: {_ref_link(item["ref"])}</p>')
    out.append("  </section>")
    return "\n".join(out)


def _link(item: dict, note: str = "") -> str:
    extra = ", ".join(x for x in (WHERE_LABEL.get(item.get("where"), ""), str(item.get("project") or ""), note) if x)
    return f'<a href="#{_e(item["id"])}">{_e(_title(item))}</a>' + (f" ({_e(extra)})" if extra else "")


def _words(verdict, note) -> str:
    return " \u2014 ".join(str(x) for x in (verdict, note) if x)


def summary(items: list, page: dict, placed: dict, chk: dict, now: float) -> str:
    mine = [i for i in items if waiting_on_owner(i)]
    lists = {k: [i for i in mine if placed.get(i["id"]) == k] for k in ("focus", "phone", "pc")}
    out = ['  <section id="answer" class="summary">', "    <h2>Summary</h2>"]
    parts = []
    if page.get("focus_title"):
        parts.append(f'<span data-count="#focus-list">{len(lists["focus"])}</span> in {_e(page["focus_title"])}')
    parts.append(f'<span data-count="#phone-list">{len(lists["phone"])}</span>'
                 + (" more" if page.get("focus_title") else "") + " on the phone")
    parts.append(f'<span data-count="#pc-list">{len(lists["pc"])}</span> at the computer')
    out.append(f'    <p><strong><span data-count="all">{len(mine)}</span> items need you</strong>: '
               + ", ".join(parts) + ".</p>")
    out.append('    <table><thead><tr><th></th><th class="num">Phone</th><th class="num">Computer</th>'
               '<th class="num">All</th></tr></thead><tbody>')
    for g in GROUPS:
        ph = sum(1 for i in mine if i.get("group") == g and i.get("where") == "phone")
        pc = sum(1 for i in mine if i.get("group") == g and i.get("where") == "pc")
        out.append(f'      <tr><td>{GROUP_HEADING[g]}</td><td class="num">{ph}</td><td class="num">{pc}</td>'
                   f'<td class="num">{ph + pc}</td></tr>')
    out.append("    </tbody></table>")
    held = [i for i in mine if any(f.startswith("You answered") for f in chk["flags"].get(i["id"], []))]
    if held:
        out.append("    <p><strong>Answered, not passed on yet</strong> (marked below):</p><ul>")
        out += [f"      <li>{_link(i)}</li>" for i in held]
        out.append("    </ul>")
    first = [i for i in now_list(items, len(items)) if i.get("group") in ("broken", "blocks") and i not in held]
    if first:
        out.append("    <p><strong>First</strong> (broken, then what blocks work, in the sessions' own order):</p><ol>")
        out += [f"      <li>{_link(i, GROUP_LABEL[i['group']].lower())}"
                + (f": {_e(i['why'])}" if i.get("why") else "") + "</li>" for i in first[:FIRST_MAX]]
        out.append("    </ol>")
        if len(first) > FIRST_MAX:
            out.append(f'    <p class="meta">{len(first) - FIRST_MAX} more broken or blocking items are in the '
                       "lists below.</p>")
    new = sorted([i for i in mine if not i.get("imported") and epoch(i.get("added"))
                  and now - epoch(i.get("added")) <= NEW_WITHIN_S],
                 key=lambda i: -epoch(i.get("added")))
    if new:
        out.append("    <p><strong>New in the last day:</strong></p><ul>")
        out += [f"      <li>{_link(i)}, added {shown(i.get('added'))}</li>" for i in new[:SUMMARY_MAX]]
        out.append("    </ul>")
    routed = sorted([i for i in items if is_open(i) and (i.get("answer") or {}).get("routed_to")],
                    key=lambda i: -epoch(i["answer"].get("at") or i["answer"].get("routed_at")))
    if routed:
        out.append("    <p><strong>Answered, with the session</strong> (it acts and closes the item):</p><ul>")
        for i in routed[:SUMMARY_MAX * 2]:
            a = i["answer"]
            out.append(f"      <li>{_e(_title(i))} ({_e(i.get('project'))}): you answered "
                       f"{shown(a.get('at') or a.get('routed_at'))} <span class=\"words\">\u201c"
                       f"{_e(_words(a.get('verdict'), a.get('note')))}\u201d</span>, with {_e(a.get('routed_to'))}"
                       "</li>")
        out.append("    </ul>")
    done = sorted([i for i in items if i.get("closed") and i["closed"].get("via") != "rewrite"
                   and now - epoch(i["closed"].get("at")) <= FINISHED_WITHIN_S],
                  key=lambda i: -epoch(i["closed"].get("at")))
    if done:
        out.append("    <p><strong>Finished recently:</strong></p><ul>")
        for i in done[:SUMMARY_MAX]:
            c = i["closed"]
            yours = _words(c.get("verdict"), c.get("answer_note"))
            out.append(f"      <li>{_e(_title(i))} ({_e(i.get('project'))}): closed {shown(c.get('at'))}"
                       + (f' <span class="words">(your answer: \u201c{_e(yours)}\u201d)</span>' if yours else "")
                       + (f" {_e(c.get('note'))}" if c.get("note") else "") + "</li>")
        out.append("    </ul>")
    out.append(f'    <p class="meta">Made from the projects\' item files at {_STAMP}. {_e(page.get("footer"))}</p>')
    out.append("  </section>")
    return "\n".join(out)


def _list_heading(lid: str, title: str, n: int, suffix: str = "") -> str:
    return (f'  <h2 id="{lid}" style="margin:28px 0 10px;font-size:1.25rem">{_e(title)}: '
            f'<span data-count="group">{n}</span> items{_e(suffix)}</h2>')


def body_html(items: list, cfg: dict, chk: dict, now: float) -> str:
    page = cfg["page"]
    mine = [i for i in items if waiting_on_owner(i)]
    placed = {i["id"]: list_of(i, page) for i in mine}
    blocks = [b for b in cfg.get("blocks") or [] if isinstance(b, dict) and b.get("html")]
    out = ["<header>", f"  <h1>{_e(page.get('heading') or page.get('title'))}</h1>"]
    if page.get("intro"):
        out.append(f'  <p class="meta">{_e(page["intro"])}</p>')
    out += ["</header>", "<main>", '<div style="overflow-wrap:anywhere">', "",
            summary(items, page, placed, chk, now), ""]

    def section(lid: str, title: str, note: str, members: list, grouped: bool, suffix: str = ""):
        tops = [b for b in blocks if b.get("list") == lid]
        if not members and not tops:
            return
        out.append(_list_heading(f"{lid}-list", title, len(members), suffix))
        if note:
            out.append(f'  <p class="meta">{_e(note)}</p>')
        out.append("")
        for b in tops:
            out.extend([str(b["html"]).strip(), ""])
        members = sorted(members, key=priority_key)
        for g in GROUPS:
            inside = [i for i in members if i.get("group") == g]
            if not inside:
                continue
            if grouped:
                out.extend([f'  <h3 style="margin:20px 0 8px">{GROUP_HEADING[g]} '
                            f'(<span data-count="group">{len(inside)}</span>)</h3>', ""])
            for i in inside:
                out.extend([render_item(i, chk["flags"].get(i["id"], [])), ""])

    if page.get("focus_title"):
        section("focus", page["focus_title"], page.get("focus_note"),
                [i for i in mine if placed[i["id"]] == "focus"], False)
    section("phone", "On the phone", page.get("phone_note"), [i for i in mine if placed[i["id"]] == "phone"],
            True, " (decisions and taps)")
    section("pc", "At the computer", page.get("pc_note"), [i for i in mine if placed[i["id"]] == "pc"], True,
            " (hands-on steps)")
    for b in blocks:
        if b.get("list") not in ("focus", "phone", "pc"):
            out.extend([str(b["html"]).strip(), ""])
    out += ["</div>", "</main>"]
    return "\n".join(out)


def render(items: list, cfg: dict, now: float, answers: dict | None = None, ref_states: dict | None = None,
           live_projects=None) -> tuple:
    """(the page's HTML, its content hash, the checks). The hash leaves out the render time, so an unchanged page
    is never rewritten (or republished) just because time passed."""
    chk = checks(items, cfg["page"], now, answers, ref_states, live_projects)
    body = body_html(items, cfg, chk, now)
    page = cfg["page"]
    digest = hashlib.sha1((str(page.get("title")) + "\n" + body).encode("utf-8")).hexdigest()
    stamp = time.strftime("%d %b %Y %H:%M", time.localtime(now)).lstrip("0")
    text = (TEMPLATE.read_text(encoding="utf-8").replace("{{TITLE}}", _e(page.get("title")))
            .replace("{{HASH}}", digest).replace("{{BODY}}", body.replace(_STAMP, stamp)))
    return text, digest, chk


_HASH = re.compile(r'<meta name="gnomonkit:page-hash" content="([0-9a-f]*)">')


def write(page_path, items: list, cfg: dict, now: float, answers: dict | None = None,
          ref_states: dict | None = None, live_projects=None) -> dict:
    """Render to the saved page, written only when the content changed. {changed, path, open, checks}."""
    page_path = Path(page_path)
    text, digest, chk = render(items, cfg, now, answers, ref_states, live_projects)
    try:
        m = _HASH.search(page_path.read_text(encoding="utf-8"))
        same = bool(m and m.group(1) == digest)
    except OSError:
        same = False
    if not same:
        page_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = page_path.with_name(f".{page_path.name}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, page_path)
    return {"changed": not same, "path": str(page_path), "open": sum(1 for i in items if waiting_on_owner(i)),
            "checks": chk}


# ---- the dashboard's JSON (board.json `needs_you`, docs/WHAT-NEEDS-YOU.md) --------------------------------
def ref_url(ref: str) -> str | None:
    if not _REF.match(ref or ""):
        return None
    repo, num = ref.split("#")
    return f"https://github.com/{repo}/issues/{num}"


def needs_you(items: list, cfg: dict, now: float, answers: dict | None = None, ref_states: dict | None = None,
              live_projects=None) -> dict:
    """The Needs-you view's data, version 1: what waits on the owner in priority order, what the owner answered that a
    session has, what was finished in the last days, and the counts."""
    page = cfg["page"]
    chk = checks(items, page, now, answers, ref_states, live_projects)

    def base(i):
        return {"id": i["id"], "number": i.get("number"), "title": str(i.get("title") or ""),
                "project": str(i.get("project") or ""), "ref": str(i.get("ref") or ""),
                "ref_url": ref_url(str(i.get("ref") or ""))}
    waiting = []
    for i in now_list(items, len(items)):
        a = i.get("answer") or {}
        held = bool(str(a.get("verdict") or "").strip()) or any(f.startswith("You answered")
                                                               for f in chk["flags"].get(i["id"], []))
        if held and not a.get("verdict"):
            a = (answers or {}).get(i["id"]) or {}
        waiting.append({**base(i), "group": i.get("group"), "rank": i.get("rank", DEFAULT_RANK),
                        "why": str(i.get("why") or ""), "where": i.get("where"), "focus": list_of(i, page) == "focus",
                        "options": list(i.get("options") or []), "steps": list(i.get("steps") or []),
                        "body_html": str(i.get("body") or "").strip(), "body_text": _plain(i.get("body") or ""),
                        "owner": str(i.get("owner") or ""), "added": i.get("added"), "confirmed": i.get("confirmed"),
                        "state": "held" if held else "open",
                        "answer": ({"verdict": a.get("verdict", ""), "note": a.get("note", ""), "at": a.get("at", "")}
                                   if held else None),
                        "flags": list(chk["flags"].get(i["id"], []))})
    answered = [{**base(i), "answer": {k: (i["answer"].get(k) or "") for k in ("verdict", "note", "at")},
                 "routed_to": i["answer"].get("routed_to"), "routed_at": i["answer"].get("routed_at")}
                for i in sorted([i for i in items if is_open(i) and (i.get("answer") or {}).get("routed_to")],
                                key=lambda i: -epoch(i["answer"].get("routed_at")))]
    finished = [{**base(i), "closed": dict(i["closed"])}
                for i in sorted([i for i in items if i.get("closed") and i["closed"].get("via") != "rewrite"
                                 and now - epoch(i["closed"].get("at")) <= FINISHED_WITHIN_S],
                                key=lambda i: -epoch(i["closed"].get("at")))]
    return {"v": 1, "generated_at": iso(now),
            "counts": {"total": len(waiting),
                       "by_group": {g: sum(1 for w in waiting if w["group"] == g) for g in GROUPS},
                       "by_where": {w: sum(1 for x in waiting if x["where"] == w) for w in WHERE},
                       "answered": len(answered), "held": sum(1 for w in waiting if w["state"] == "held")},
            "items": waiting, "answered": answered, "finished": finished,
            "settings": {"focus_title": page.get("focus_title") or "",
                         "focus_projects": list(page.get("focus_projects") or []),
                         "confirm_days": page.get("confirm_days"), "stale_days": page.get("stale_days")}}


def needs_you_saved(page_path=None, base=None, now: float | None = None, live_projects=None) -> dict | None:
    """needs_you() from the files on this machine; None when no project has an item file. A file that cannot be
    read is named in "errors" (the rest still show): a broken file never reads as "nothing needs you"."""
    from interjector import ownerpage as OP
    page_path = Path(page_path) if page_path else OP.page_path("")
    if not projects(base):
        return None
    now = time.time() if now is None else now
    items, errors = load_all_safe(base)
    try:
        cfg = load_page(page_path)
    except PageError as e:
        cfg, errors = {"page": dict(DEFAULT_PAGE), "blocks": []}, errors + [str(e)]
    out = needs_you(items, cfg, now, read_json(answers_path(page_path), {}),
                    read_json(ref_states_path(page_path), {}), live_projects)
    out["errors"] = errors
    return out


def export_path(page_path) -> Path:
    """Where `page render` writes the static export: next to the published page's local copy, never over it."""
    return Path(page_path).with_name("needs-you.html")


# ---- side files ------------------------------------------------------------------------------------------
def answers_path(page_path) -> Path:
    return Path(page_path).with_name("answers-seen.json")


def ref_states_path(page_path) -> Path:
    return Path(page_path).with_name("ref-states.json")


def read_json(path, default):
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8"))
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def save_answers_seen(page_path, answers: dict) -> None:
    """Keep the store's answers as the drain last read them (render marks an open item that has one)."""
    try:
        _write(answers_path(page_path), answers or {})
    except OSError:
        pass


def routing_items(items: list) -> dict:
    """{id: {id, title, ref, project}}: what ownerpage.owner_of and answer_text read, for every open item."""
    return {str(i["id"]): {"id": str(i["id"]), "title": _title(i), "ref": str(i.get("ref") or ""),
                           "project": str(i.get("project") or ""), "owner": str(i.get("owner") or "")}
            for i in items if is_open(i)}


def apply_answers(outcomes, base=None, now: float | None = None, via: str = "") -> dict:
    """Record answers on their items: [(id, verdict, note, at, session or "")], each under its own project's lock.
    A routed answer takes the item off the owner's list; one no session took stays on it, marked. An answer for an
    id no readable file holds open is returned as missing. {"routed": [ids], "held": [ids], "missing": [ids]}."""
    now = time.time() if now is None else now
    out = {"routed": [], "held": [], "missing": []}
    for sid, verdict, note, at, who in outcomes or []:
        p = project_of_item(sid, base)
        ok = False
        if p is not None:
            try:
                ok = edit_project(p, lambda items: record_answer(items, sid, verdict, note, at, routed_to=who,
                                                                 now=now, via=via), base)
            except PageError:
                ok = False
        out["routed" if ok and who else "held" if ok else "missing"].append(sid)
    return out


def render_saved(page_path, base=None, now: float | None = None, live_projects=None) -> dict:
    """Render every project's items to the static export (export_path, never the published page's own copy)
    with the saved answers and work item states."""
    now = time.time() if now is None else now
    return write(export_path(page_path), load_all(base), load_page(page_path), now,
                 read_json(answers_path(page_path), {}), read_json(ref_states_path(page_path), {}), live_projects)


def answers_from_docs(docs) -> dict:
    """{section id: {verdict, note, at}} from the store's documents as db_list gives them."""
    out = {}
    for d in docs or []:
        if not isinstance(d, dict):
            continue
        data = d.get("data") if isinstance(d.get("data"), dict) else d
        sid = str(d.get("id") or data.get("section") or "")
        if sid:
            out[sid] = {"verdict": str(data.get("verdict") or ""), "note": str(data.get("note") or ""),
                        "at": str(data.get("at") or "")}
    return out


def refs_by_repo(items: list) -> dict:
    out = {}
    for it in items:
        ref = str(it.get("ref") or "")
        if is_open(it) and _REF.match(ref):
            repo, num = ref.split("#")
            out.setdefault(repo, set()).add(int(num))
    return out


def graphql_states(by_repo: dict) -> str:
    """One GraphQL query reading every work item's state (issue or pull request)."""
    parts = []
    for n, (repo, nums) in enumerate(sorted(by_repo.items())):
        owner, name = repo.split("/", 1)
        fields = " ".join(f"n{x}: issueOrPullRequest(number: {x}) {{ ... on Issue {{ state stateReason }} "
                          f"... on PullRequest {{ state }} }}" for x in sorted(nums))
        parts.append(f"r{n}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {fields} }}")
    return "query { " + " ".join(parts) + " }"


def states_from_graphql(by_repo: dict, reply: dict) -> dict:
    out = {}
    d = (reply or {}).get("data") or {}
    for n, (repo, nums) in enumerate(sorted(by_repo.items())):
        r = d.get(f"r{n}") or {}
        for x in sorted(nums):
            node = r.get(f"n{x}") or {}
            st = str(node.get("state") or "").upper()
            if st == "CLOSED" and node.get("stateReason"):
                st += ":" + str(node["stateReason"]).upper()      # an issue: COMPLETED, NOT_PLANNED, DUPLICATE
            if st:
                out[f"{repo}#{x}"] = st
    return out


def ref_done(state: str) -> bool:
    """The work item is done: an issue closed as completed, or a merged pull request. Only these close an item by
    themselves; any other closing (not planned, a duplicate, a pull request closed unmerged) is flagged to its
    session instead."""
    return str(state or "").upper() in ("CLOSED:COMPLETED", "MERGED")


def ref_finished(state: str) -> bool:
    """Closed in any way, or merged."""
    st = str(state or "").upper()
    return st == "MERGED" or st.split(":")[0] == "CLOSED"


def state_words(state: str) -> str:
    st = str(state or "").upper()
    if st == "MERGED":
        return "merged"
    if ":" in st:
        return "closed as " + st.split(":", 1)[1].lower().replace("_", " ")
    return st.lower() or "unknown"


# ---- import from a hand-made page --------------------------------------------------------------------------
_TOKENS = re.compile(r'<h2 id="([^"]+)"[^>]*>(.*?)</h2>|<h3[^>]*>(.*?)</h3>'
                     r'|<section id="([^"]+)"( data-ask="[^"]*")?[^>]*>(.*?)</section>', re.S)
_LABEL_GROUP = (("broken", "broken"), ("block", "blocks"), ("tonight", "blocks"), ("start now", "blocks"),
                ("urgent", "blocks"), ("wanted", "wanted"), ("soon", "wanted"), ("information", "wanted"))


def _plain(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")).split())


def _group_of_heading(text: str) -> str | None:
    t = _plain(text).lower()
    for key, g in (("broken", "broken"), ("block", "blocks"), ("wanted", "wanted"), ("optional", "optional")):
        if t.startswith(key):
            return g
    return None


def _group_of_label(label: str) -> str:
    t = _plain(label).lower()
    for key, g in _LABEL_GROUP:
        if t.startswith(key):
            return g
    return "optional"


def _where_of_meta(meta: str) -> str:
    t = _plain(meta).lower()
    if "phone" in t:
        return "phone"
    return "pc" if re.search(r"\bpc\b|computer", t) else "phone"


def _project_of(sid: str, shown_project: str, ref: str, mapping: dict) -> str:
    """The project folder for an imported item, from the mapping ({"names": {shown name: folder},
    "prefixes": {id prefix: folder}, "ids": {id: folder}}): the item's own id, then its shown project name,
    then its work item's repository name, then the longest id prefix."""
    ids, names, prefixes = mapping.get("ids") or {}, mapping.get("names") or {}, mapping.get("prefixes") or {}
    if sid in ids:
        return ids[sid]
    low = {str(k).lower(): v for k, v in names.items()}
    if shown_project and shown_project.lower() in low:
        return low[shown_project.lower()]
    repo = ref.split("#")[0].split("/")[-1].lower() if ref else ""
    if repo and repo in low:
        return low[repo]
    for p in sorted(prefixes, key=len, reverse=True):
        if sid.startswith(p):
            return prefixes[p]
    return ""


_TEXT_REF = re.compile(r"(?<![\w/.-])(?:([A-Za-z0-9_.-]+)/)?([A-Za-z0-9_.-]*[A-Za-z][A-Za-z0-9_.-]*)#(\d+)\b")


def _ref_in_text(fragment: str, default_owner: str = "") -> str:
    """The first work item a section's own text names (`owner/name#N`, or `name#N` with the mapping's
    default_owner), '' when there is none."""
    for m in _TEXT_REF.finditer(_plain(fragment)):
        owner = m.group(1) or default_owner
        if owner:
            return f"{owner}/{m.group(2)}#{m.group(3)}"
    return ""


def import_page(page: str, now: float, mapping: dict | None = None) -> dict:
    """{"page": settings, "blocks": [...], "items": {project: [items]}, "unassigned": [ids]} for a hand-made
    page. Every answerable section becomes an item (id, number, title, answer options, list, group and place kept;
    the body kept as HTML) in the project the mapping names; every other section except the summary (`answer`)
    becomes a block. Lists come from `<h2 id=...>` headings ("phone" or "computer" in the id or title is that list,
    the first other one the focus list), groups from `<h3>` headings, or from the item's own label."""
    from interjector import ownerpage as OP
    mapping = mapping or {}
    cfg = {"page": dict(DEFAULT_PAGE), "blocks": []}
    out, unassigned, seen = {}, [], set()
    title = re.search(r"<title>(.*?)</title>", page or "", re.S)
    if title:
        cfg["page"]["title"] = _plain(title.group(1))
    h1 = re.search(r"<h1>(.*?)</h1>", page or "", re.S)
    if h1:
        cfg["page"]["heading"] = re.sub(r",\s*\d{1,2} \w+$", "", _plain(h1.group(1)))
    main = page[page.find("<main"):] if "<main" in (page or "") else (page or "")
    refs = {i["id"]: i for i in OP.items(page or "")}
    lst, grp, seen_item, rank, read = None, None, False, 0, 0
    for m in _TOKENS.finditer(main):
        read += 1 if m.group(4) is not None else 0
        if m.group(1) is not None:
            hid, htext = m.group(1), _plain(m.group(2))
            low = (hid + " " + htext).lower()
            note_m = re.match(r'\s*<p class="meta">(.*?)</p>', main[m.end():m.end() + 2000], re.S)
            note = _plain(note_m.group(1)) if note_m else ""
            if "phone" in low:
                lst = "phone"
                cfg["page"]["phone_note"] = note or cfg["page"]["phone_note"]
            elif "computer" in low or hid.startswith("pc"):
                lst = "pc"
                cfg["page"]["pc_note"] = note or cfg["page"]["pc_note"]
            elif not cfg["page"].get("focus_title"):
                lst = "focus"
                cfg["page"]["focus_title"], cfg["page"]["focus_note"] = htext.split(":")[0].strip(), note
            else:
                lst = "end"
            grp, seen_item = None, False
            continue
        if m.group(3) is not None:
            grp = _group_of_heading(m.group(3))
            continue
        sid, ask, inner = html.unescape(m.group(4)), m.group(5), m.group(6)
        if ask is None:
            if sid != "answer" and lst is not None:
                cfg["blocks"].append({"id": sid, "list": lst if not seen_item and lst != "end" else "end",
                                      "html": m.group(0).strip()})
            continue
        if sid in seen:
            raise PageError(f"the page holds section {sid} twice")
        seen.add(sid)
        seen_item, rank = True, rank + 1
        options = html.unescape(re.match(r' data-ask="([^"]*)"', ask).group(1))
        h2 = re.search(r"<h2>(.*?)</h2>", inner, re.S)
        head = _plain(h2.group(1)) if h2 else sid
        nm = re.match(r"(\d+)\.\s+(.*)", head)
        number, ttl = (int(nm.group(1)), nm.group(2)) if nm else (None, head)
        rest = inner[h2.end():] if h2 else inner
        meta_m = re.match(r'\s*<p class="meta">(.*?)</p>', rest, re.S)
        meta, label = "", ""
        if meta_m:
            meta, rest = meta_m.group(1).strip(), rest[meta_m.end():]
            lm = re.match(r"<strong>(.*?)</strong>\s*(?:&middot;|\u00b7)?\s*", meta, re.S)
            if lm:
                label, meta = lm.group(1), meta[lm.end():].strip()
        where = "phone" if lst == "phone" else "pc" if lst == "pc" else _where_of_meta(meta)
        group = grp if (lst in ("phone", "pc") and grp) else _group_of_label(label)
        pm = re.search(r"project ([A-Za-z0-9][\w .-]*?)\s*(?:&middot;|\u00b7|$|<|\()", meta)
        ref = (refs.get(sid) or {}).get("ref") or _ref_in_text(rest, mapping.get("default_owner") or "")
        shown_project = pm.group(1).strip() if pm else ""
        project = _project_of(sid, shown_project, ref, mapping)
        if not project:
            unassigned.append(sid)
            continue
        body = "\n".join(ln.rstrip() for ln in rest.strip("\n").splitlines()).strip()
        out.setdefault(project, []).append(_clean({
            "id": sid, "number": number, "title": ttl, "group": group, "rank": rank, "why": "", "where": where,
            "focus": lst == "focus", "meta": meta, "body": ("    " + body) if body else "", "steps": [],
            "options": [o.strip() for o in options.split("|") if o.strip()], "owner": "", "ref": ref,
            "added": iso(now), "confirmed": iso(now), "imported": True, "project": project}))
    # every section on the page against those read: one written another way, or outside <main>, is not lost quietly
    return {"page": cfg["page"], "blocks": cfg["blocks"], "items": out, "unassigned": unassigned,
            "sections": len(re.findall(r"<section[\s>]", page or "")), "read_sections": read}


def compare(page_a: str, page_b: str) -> dict:
    """Item ids, titles, answer options and list counts of two pages, and what differs."""
    from interjector import ownerpage as OP

    def shape(p):
        counts = {}
        for m in re.finditer(r'<h2 id="([^"]+)"[^>]*>[^<]*<span data-count="group">(\d+)</span>', p or ""):
            counts[m.group(1)] = int(m.group(2))
        return {i["id"]: (i["title"], tuple(i["options"])) for i in OP.items(p)}, counts
    a, ca = shape(page_a)
    b, cb = shape(page_b)
    return {"items": [len(a), len(b)], "missing": sorted(set(a) - set(b)), "extra": sorted(set(b) - set(a)),
            "title_differs": sorted(k for k in set(a) & set(b) if a[k][0] != b[k][0]),
            "options_differ": sorted(k for k in set(a) & set(b) if a[k][1] != b[k][1]),
            "counts": [ca, cb]}
