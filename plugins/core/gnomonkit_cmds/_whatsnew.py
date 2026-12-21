"""What is new after an update: the release notes the core plugin carries, and who has seen which.

The notes. Each release adds one file to the core plugin's `whats-new/` folder, written from its commit's
trailers by `scripts/release_notes.py add` (docs/RELEASING.md):

    {"format": 1, "entries": [{"versions": {"core": "1.74.0", "interjector": "1.74.0"},
                               "date": "2026-12-05", "note": "One plain sentence.",
                               "attention": "behaviour-change",          (optional)
                               "ask": [{"key": "queue.hidden_desktop", "os": ["windows"]}]}]}   (optional)

`os` (optional, windows | macos | linux) limits the note to those systems: elsewhere it is neither shown nor
counted. `attention` is one of ATTENTION_KINDS: such a note is listed first. `"maintenance": true` marks an internal
change (the seeded history uses it): the notice only counts it, `whats-new --all` lists it. `ask` names a profile setting that the
release added and that needs the user's choice: the notice asks it, the way onboarding does, when the user
has not set it and the release applies to this OS.

Who has seen what. `<GNOMONKIT_HOME>/whats-new/seen.json` holds, per plugin, the highest version a notice was
shown (or recorded) for: {"versions": {"core": "1.74.0", ...}}. It is per user, so a version is told once
across every project and session. `claim()` updates it under an exclusive lock file before anything is
printed, so two sessions starting at once never both show the same notice.

Standard library only; never raises out of the hook path (the hook catches everything anyway).
"""
from __future__ import annotations

import json
import os
import re
import sys
import textwrap
import time

from . import _common as C

FORMAT = 1
ATTENTION_KINDS = ("behaviour-change", "new-refusal", "action-needed")
ATTENTION_WORDS = {"behaviour-change": "behaviour change", "new-refusal": "new refusal",
                   "action-needed": "action needed"}
PLUGINS = ("core", "interjector", "supply-chain", "portal")
OSES = ("windows", "macos", "linux")
MODES = ("all", "attention", "off")
MAX_LINES = 16          # printed lines of notes (wrapped, headings included) in the session-start notice
ATTENTION_LINES = 10    # of those, the most the "needs your attention" notes take before a pointer line
MIN_OTHERS = 2          # the newest notes that are not attention items are always shown, up to this many
WRAP = 100              # a note line wraps at this width
LOCK_STALE = 30         # seconds after which a lock file left by a crashed session is broken
LOCK_WAIT = 2.0         # seconds a session waits for another one's lock before it leaves the notice to it
MAX_ASKS = 2            # session starts that ask an update's new setting while it stays at its default
SNAPSHOT_DAYS = 60      # how far back an existing user's session snapshots count as their previous version
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def vtuple(v) -> tuple | None:
    m = _VERSION.match(str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def notes_dir() -> str:
    return os.path.join(C.core_dir(), "whats-new")


def state_dir() -> str:
    return os.path.join(C.gnomonkit_home(), "whats-new")


def seen_path() -> str:
    return os.path.join(state_dir(), "seen.json")


# ---- the notes --------------------------------------------------------------------------------
def clean_entry(e) -> dict | None:
    """One entry as the reader trusts it, or None. Text is capped and stripped of control characters."""
    if not isinstance(e, dict) or not isinstance(e.get("note"), str) or not isinstance(e.get("versions"), dict):
        return None
    versions = {p: v for p, v in e["versions"].items() if p in PLUGINS and vtuple(v)}
    note = re.sub(r"[\x00-\x1f\x7f]+", " ", e["note"]).strip()[:400]
    if not versions or not note:
        return None
    out = {"versions": versions, "note": note, "date": str(e.get("date") or "")[:10]}
    oses = [o for o in (e.get("os") if isinstance(e.get("os"), list) else []) if o in OSES]
    if oses:
        out["os"] = oses
    if e.get("maintenance") is True:
        out["maintenance"] = True       # internal: counted in the notice, listed only by `whats-new --all`
        return out
    if e.get("attention") in ATTENTION_KINDS:
        out["attention"] = e["attention"]
    asks = []
    for a in e.get("ask") or []:
        if isinstance(a, dict) and isinstance(a.get("key"), str) and a["key"] in C.SCHEMA_BY_KEY:
            oses = [o for o in (a.get("os") or []) if o in OSES]
            asks.append({"key": a["key"], "os": oses})
    if asks:
        out["ask"] = asks
    return out


def load_notes(folder: str | None = None, os_name: str | None = None) -> list:
    """Every entry the plugin carries for this OS (`os_name`; "all" for every OS), newest first (by date,
    then by the highest version it names)."""
    folder = folder or notes_dir()
    os_name = os_name or this_os()
    out = []
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return []
    for n in names:
        try:
            with open(os.path.join(folder, n), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        for e in (data.get("entries") if isinstance(data, dict) else None) or []:
            c = clean_entry(e)
            if c and (os_name == "all" or not c.get("os") or os_name in c["os"]):
                out.append(c)
    out.sort(key=lambda e: (e["date"], max(vtuple(v) for v in e["versions"].values())), reverse=True)
    return out


def in_range(entry: dict, base: dict, current: dict) -> bool:
    """True when the entry names a plugin whose version moved past `base` and is at or below `current`.
    A plugin with no base (installed since) does not count: onboarding covers what is new to the user."""
    for p, v in entry["versions"].items():
        b, c, t = vtuple(base.get(p)), vtuple(current.get(p)), vtuple(v)
        if b and c and t and b < t <= c:
            return True
    return False


def between(notes: list, base: dict, current: dict) -> list:
    return [e for e in notes if in_range(e, base, current)]


# ---- versions --------------------------------------------------------------------------------
def claude_home() -> str:
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p or ""))


def marketplace_of(root: str) -> str | None:
    """The marketplace an installed plugin came from: its cache folder is .../cache/<marketplace>/<plugin>/<version>."""
    parts = os.path.normpath(root).split(os.sep)
    if len(parts) >= 4 and parts[-4].lower() == "cache":
        return parts[-3]
    return None


def loaded_versions(cwd: str, root: str | None = None) -> dict:
    """{plugin: version} for the Gnomonkit plugins this session loaded: core from its own plugin.json, the
    others from installed_plugins.json for the same marketplace (an entry for this project first, then the
    user's), when they are enabled."""
    root = root or C.core_dir()
    out = {}
    v = (_read_json(os.path.join(root, ".claude-plugin", "plugin.json")) or {}).get("version")
    if vtuple(v):
        out["core"] = v
    market = marketplace_of(root)
    if not market:
        return out
    home = claude_home()
    enabled: dict = {}
    for path in (os.path.join(home, "settings.json"), os.path.join(cwd, ".claude", "settings.json"),
                 os.path.join(cwd, ".claude", "settings.local.json")):
        data = _read_json(path)
        if isinstance(data, dict) and isinstance(data.get("enabledPlugins"), dict):
            enabled.update(data["enabledPlugins"])
    installed = ((_read_json(os.path.join(home, "plugins", "installed_plugins.json")) or {}).get("plugins") or {})
    for p in PLUGINS:
        key = "%s@%s" % (p, market)
        if p == "core" or not enabled.get(key):
            continue
        entries = [e for e in installed.get(key) or [] if isinstance(e, dict)]
        here = [e for e in entries if e.get("scope") in ("local", "project") and _norm(e.get("projectPath")) == _norm(cwd)]
        for e in here + [e for e in entries if e.get("scope") == "user"]:
            if vtuple(e.get("version")):
                out[p] = e["version"]
                break
    return out


def snapshot_base(current: dict) -> dict:
    """For a user who had Gnomonkit before this notice existed: per plugin, the newest version older than
    the current one that a recent session recorded (the update check's per-session snapshots). Empty when
    there are none, which is also what a fresh install has."""
    folder = os.path.join(C.gnomonkit_home(), "freshness", "sessions")
    best: dict = {}
    cutoff = time.time() - SNAPSHOT_DAYS * 86400
    try:
        found = []
        for n in os.listdir(folder):
            if n.endswith(".json"):
                p = os.path.join(folder, n)
                m = os.path.getmtime(p)
                if m >= cutoff:
                    found.append((m, p))
    except OSError:
        return {}
    for _m, path in sorted(found, reverse=True)[:500]:     # the newest first, recent ones only
        data = _read_json(path)
        versions = data.get("versions") if isinstance(data, dict) else None
        if not isinstance(versions, dict):
            continue
        for key, v in versions.items():
            p = str(key).split("@", 1)[0]
            t, c = vtuple(v), vtuple(current.get(p))
            if p in current and t and c and t < c and (p not in best or t > vtuple(best[p])):
                best[p] = v
    return best


# ---- the state ------------------------------------------------------------------------------
def read_seen() -> dict | None:
    data = _read_json(seen_path())
    if isinstance(data, dict) and isinstance(data.get("versions"), dict):
        return {p: v for p, v in data["versions"].items() if p in PLUGINS and vtuple(v)}
    return None


def read_last() -> dict:
    """The last update a notice was recorded for: {"from": {...}, "to": {...}}, or {}."""
    data = _read_json(seen_path())
    last = data.get("last") if isinstance(data, dict) else None
    if isinstance(last, dict) and isinstance(last.get("from"), dict) and isinstance(last.get("to"), dict):
        return last
    return {}


def read_pending() -> dict:
    """{setting key: times asked} for questions an update notice asked that may still be unanswered."""
    data = _read_json(seen_path())
    p = data.get("pending_asks") if isinstance(data, dict) else None
    return {k: int(v) for k, v in p.items() if k in C.SCHEMA_BY_KEY and isinstance(v, int)} \
        if isinstance(p, dict) else {}


def write_seen(versions: dict, last: dict | None = None, pending: dict | None = None) -> None:
    data = {"versions": versions, "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    last = last if last is not None else read_last()
    if last:
        data["last"] = last
    pending = pending if pending is not None else read_pending()
    if pending:
        data["pending_asks"] = pending
    C.atomic_write(seen_path(), json.dumps(data, indent=1, sort_keys=True) + "\n")


def unanswered(key: str) -> bool:
    try:
        return C.setting(key)[1] == "default"
    except Exception:  # noqa: BLE001
        return False


def has_pending() -> bool:
    return bool(read_pending())


def remember_asks(keys: list) -> None:
    """Record that a notice asked these (once so far), so an unread notice does not lose them."""
    with Lock() as lock:
        if not lock.held:
            return
        pending = read_pending()
        for k in keys:
            pending.setdefault(k, 1)
        write_seen(read_seen() or {}, pending=pending)


def take_due_asks() -> list:
    """The settings to ask once more: asked fewer than MAX_ASKS times and still at their default. Counts
    them as asked; drops the ones answered or asked enough. Under the lock, so two sessions ask once."""
    with Lock() as lock:
        if not lock.held:
            return []
        pending, due = read_pending(), []
        for k, n in sorted(pending.items()):
            if n < MAX_ASKS and unanswered(k):
                pending[k] = n + 1
                due.append(C.SCHEMA_BY_KEY[k])
        keep = {k: n for k, n in pending.items() if unanswered(k)}   # whats-new lists them until answered
        if keep != read_pending() or due:
            write_seen(read_seen() or {}, pending=keep or {})
        return due


def waiting_asks() -> list:
    """Settings an update asked about that are still at their default, for `gnomonkit whats-new`."""
    return [C.SCHEMA_BY_KEY[k] for k in sorted(read_pending()) if unanswered(k)]


class Lock:
    """An exclusive lock file under the state folder. `held` is False when another session holds it for
    longer than LOCK_WAIT: that session is telling the user, so this one says nothing.

    Known limits, accepted: a lock older than LOCK_STALE is taken to be left by a crashed session and broken.
    Two sessions that both find the same stale lock at the same instant can both break it and both go on,
    so a notice could show twice in that case (it needs a crash and a simultaneous start). A holder that
    takes longer than LOCK_STALE can lose its lock to a newcomer; the work under it takes milliseconds."""

    def __init__(self, wait: float = LOCK_WAIT):
        self.path = os.path.join(state_dir(), "lock")
        self.wait, self.held = wait, False

    def __enter__(self):
        C.ensure_dir(state_dir())
        end = time.monotonic() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > LOCK_STALE:
                        os.remove(self.path)
                        continue
                except OSError:
                    continue
            except OSError:
                return self
            if time.monotonic() >= end:
                return self
            time.sleep(0.05)

    def __exit__(self, *exc):
        if self.held:
            try:
                os.remove(self.path)
            except OSError:
                pass
        return False


def claim(current: dict) -> tuple:
    """(base versions, first_time) after recording `current` as seen; (None, False) when there is nothing
    new for this user or another session holds the lock. Recorded before anything is shown, so a notice is
    shown once per user per version, never twice."""
    with Lock() as lock:
        if not lock.held:
            return None, False
        seen = read_seen()
        first = seen is None
        base = dict(seen or {})
        if first:
            base = snapshot_base(current)
        merged = dict(seen or {})
        moved = False
        for p, v in current.items():
            if not vtuple(merged.get(p)) or vtuple(v) > vtuple(merged[p]):
                merged[p] = v
                moved = True
        if first or moved:
            write_seen(merged, {"from": base, "to": current} if base and moved else None)
        if not moved and not first:
            return None, False
        return base, first


# ---- what the user is told -------------------------------------------------------------------
def heading(entry: dict) -> str:
    return ", ".join("%s %s" % (p, entry["versions"][p]) for p in PLUGINS if p in entry["versions"])


def ordered(entries: list, attention_only: bool = False, maintenance: bool = False) -> tuple:
    """(attention entries, the rest), each newest first; maintenance entries only when asked for, last."""
    att = [e for e in entries if e.get("attention")]
    rest = [] if attention_only else [e for e in entries if not e.get("attention") and not e.get("maintenance")]
    if maintenance and not attention_only:
        rest += [e for e in entries if e.get("maintenance")]
    return att, rest


def maintenance_count(entries: list) -> int:
    return sum(1 for e in entries if e.get("maintenance"))


def note_line(e: dict, with_version: bool = True) -> str:
    tag = "[%s] " % ATTENTION_WORDS[e["attention"]] if e.get("attention") else ""
    return "  - %s%s%s" % (tag, e["note"], " (%s)" % heading(e) if with_version else "")


def wrapped(text: str, first: str, rest: str = "    ") -> list:
    return textwrap.wrap(text, WRAP, initial_indent=first, subsequent_indent=rest,
                         break_long_words=False, break_on_hyphens=False) or [first]


def note_lines(e: dict, with_version: bool = True) -> list:
    return wrapped(note_line(e, with_version)[4:], "  - ")


def render(entries: list, limit: int | None = None, attention_only: bool = False,
           maintenance: bool = False, attention_hint: str = "") -> tuple:
    """(lines, how many other notes were left out). Attention items first, then the rest grouped by
    release. With a limit, `limit` is a count of printed lines (notes wrap): attention items take at most
    ATTENTION_LINES of them and, when more remain, a line says how many and where to read them, so none is
    hidden silently; the newest other notes keep at least MIN_OTHERS places. Maintenance entries are left
    out (and not counted) unless `maintenance`."""
    att, rest = ordered(entries, attention_only, maintenance)
    lines, shown_rest = [], 0
    if att:
        lines.append("Needs your attention:")
        done = 0
        for e in att:
            block = note_lines(e)
            if limit is not None and done and len(lines) - 1 + len(block) > ATTENTION_LINES:
                break
            lines += block
            done += 1
        if done < len(att):
            lines.append("  %d more need attention%s" % (len(att) - done, ": `%s`" % attention_hint
                                                         if attention_hint else ""))
    last = None
    for e in rest:
        h = heading(e)
        block = ([] if h == last else ["%s:" % h]) + note_lines(e, with_version=False)
        if limit is not None and shown_rest >= MIN_OTHERS and len(lines) + len(block) > limit:
            break
        lines += block
        last = h
        shown_rest += 1
    return lines, len(rest) - shown_rest


def this_os() -> str:
    return "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"


def pending_asks(entries: list, os_name: str | None = None) -> list:
    """Settings the releases ask about that the user has not chosen (still at their default, from no
    option, environment or profile) and that apply to this OS. Each once, oldest release first."""
    os_name = os_name or this_os()
    out, seen = [], set()
    for e in reversed(entries):
        for a in e.get("ask") or []:
            key = a["key"]
            if key in seen or (a["os"] and os_name not in a["os"]):
                continue
            seen.add(key)
            try:
                _value, source = C.setting(key)
            except Exception:  # noqa: BLE001
                continue
            if source == "default":
                out.append(C.SCHEMA_BY_KEY[key])
    return out


def mode() -> str:
    try:
        v, _ = C.setting("notices.whats_new")
    except Exception:  # noqa: BLE001
        return "all"
    return v if v in MODES else "all"
