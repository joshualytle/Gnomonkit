"""Plans on top of work items: the pure rules (no GitHub calls, nothing is written here).

A plan is a slug and a list of GitHub milestones titled "SLUG: NAME". Each milestone's description holds
its settings and pass criteria as plain lines; each work item in it may carry two lines in its body:

    Blocked by: #3, #4          items that must be closed before this one starts
    Touches: src/api/, docs/x.md   what it changes, so two items that overlap are not started together
    Size: S | M | L             its rough size, the reference class its usage estimate is learned from

Milestone description lines (any order; other text is kept):

    Plan: SLUG
    Autonomy: step | check-ins | autopilot      (default check-ins)
    Plan branch: yes | no                       (default no: one pull request per item)
    Pass criteria:
    - a checkable statement
    Check: ...                                  (written by the commands, never by hand)

The idea of milestones with pass criteria, a separate checker, a scheduler that enforces blockers, three
autonomy modes and a rescue ladder comes from Beluga (MIT), see CREDITS.md.
"""
from __future__ import annotations

import fnmatch
import re

MODES = ("step", "check-ins", "autopilot")
DEFAULT_MODE = "check-ins"
_MODE_ALIASES = {"step": "step", "step-by-step": "step", "stepbystep": "step", "check-ins": "check-ins",
                 "checkins": "check-ins", "check-in": "check-ins", "gated": "check-ins", "autopilot": "autopilot",
                 "auto": "autopilot"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_RUNGS = 3

_BLOCKED = re.compile(r"(?im)^[ \t]*blocked[ -]by[ \t]*:?[ \t]*(?P<v>.+?)[ \t]*$")
_TOUCHES = re.compile(r"(?im)^[ \t]*touches[ \t]*:[ \t]*(?P<v>.+?)[ \t]*$")
_NUM = re.compile(r"#?(\d{1,9})")
_FIELD = re.compile(r"(?im)^[ \t]*(?P<k>plan|autonomy|plan branch|check)[ \t]*:[ \t]*(?P<v>.*?)[ \t]*$")
_CRIT_HEAD = re.compile(r"(?im)^[ \t]*pass criteria[ \t]*:?[ \t]*$")


def mode_of(text) -> str | None:
    """The canonical autonomy mode for what a person typed, or None."""
    return _MODE_ALIASES.get(re.sub(r"[\s_]+", "-", str(text or "").strip().lower()))


def title_of(slug: str, name: str) -> str:
    return "%s: %s" % (slug, name.strip())


def slug_of_title(title: str) -> str | None:
    head, sep, _ = str(title or "").partition(":")
    head = head.strip()
    return head if sep and SLUG.match(head) else None


# ---- items -----------------------------------------------------------------------------------------
def item_plan(body) -> dict:
    """{"blockers": [int], "touches": [str]} from an item's body."""
    text = str(body or "")
    blockers: list = []
    for m in _BLOCKED.finditer(text):
        for n in _NUM.findall(m.group("v")):
            if int(n) not in blockers:
                blockers.append(int(n))
    touches: list = []
    for m in _TOUCHES.finditer(text):
        for t in re.split(r"[,;]", m.group("v")):
            t = t.strip().strip("`").replace("\\", "/")
            if t and t not in touches:
                touches.append(t)
    return {"blockers": blockers, "touches": touches}


def set_item_plan(body: str, blockers=(), touches=()) -> str:
    """The body with its Blocked by / Touches lines replaced (or added at the end). Other lines are kept."""
    out = _TOUCHES.sub("", _BLOCKED.sub("", str(body or "")))
    out = re.sub(r"\n{3,}", "\n\n", out).rstrip("\n")
    lines = []
    if blockers:
        lines.append("Blocked by: " + ", ".join("#%d" % int(n) for n in blockers))
    if touches:
        lines.append("Touches: " + ", ".join(touches))
    return out + ("\n\n" + "\n".join(lines) if lines else "") + "\n"


SIZES = ("S", "M", "L")
_SIZE = re.compile(r"(?im)^[ \t]*size[ \t]*:[ \t]*(?P<v>[A-Za-z]{1,10})[ \t]*$")


def item_size(body) -> str | None:
    """S, M or L from a `Size: S|M|L` line in an item's body (the last one wins), else None."""
    found = [m.group("v").upper() for m in _SIZE.finditer(str(body or ""))]
    found = [s for s in found if s in SIZES]
    return found[-1] if found else None


def set_item_size(body: str, size: str | None) -> str:
    """The body with its Size line replaced (or added at the end); None removes it. Other lines are kept."""
    out = re.sub(r"\n{3,}", "\n\n", _SIZE.sub("", str(body or ""))).rstrip("\n")
    return out + ("\n\nSize: %s" % size.upper() if size else "") + "\n"


def _norm(path: str) -> str:
    p = str(path).strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/").lower()


def overlap(a, b) -> list:
    """The pairs (x, y) from two touches lists that can name the same file: equal, one inside the other
    (a folder and a file under it) or matched by a glob."""
    hits = []
    for x in a:
        for y in b:
            nx, ny = _norm(x), _norm(y)
            if not nx or not ny:
                continue
            if (nx == ny or nx.startswith(ny + "/") or ny.startswith(nx + "/")
                    or fnmatch.fnmatch(nx, ny) or fnmatch.fnmatch(ny, nx)):
                hits.append((x, y))
    return hits


def waiting_reasons(item: dict, open_numbers, running: list) -> list:
    """Why `item` may not start now; empty means it may. `open_numbers` is the set of item numbers that
    are not closed; `running` is [{"number", "touches"}] for the items other sessions are working on."""
    reasons = []
    for n in item.get("blockers") or []:
        if n in open_numbers:
            reasons.append("blocked by #%d (still open)" % n)
    for r in running:
        if r.get("number") == item.get("number"):
            continue
        hit = overlap(item.get("touches") or [], r.get("touches") or [])
        if hit:
            reasons.append("touches %s, which #%d is changing" % (hit[0][0] if hit[0][0] == hit[0][1]
                                                                   else "%s (vs %s)" % hit[0], r["number"]))
    return reasons


# ---- milestones ------------------------------------------------------------------------------------
def milestone_plan(desc) -> dict:
    """{"plan", "autonomy", "branch", "criteria", "check"} from a milestone description."""
    text = str(desc or "")
    fields = {m.group("k").lower(): m.group("v") for m in _FIELD.finditer(text)}
    criteria = []
    head = _CRIT_HEAD.search(text)
    if head:
        for ln in text[head.end():].splitlines():
            s = ln.strip()
            if not s:
                if criteria:
                    break
                continue
            if _FIELD.match(ln):
                break
            if s[:1] in "-*":
                criteria.append(s.lstrip("-* ").strip())
            else:
                break
    return {"plan": fields.get("plan") or None, "autonomy": mode_of(fields.get("autonomy")) or DEFAULT_MODE,
            "branch": str(fields.get("plan branch") or "").strip().lower() in ("yes", "true", "on", "1"),
            "criteria": criteria, "check": fields.get("check") or None}


def milestone_description(slug: str, autonomy: str, branch: bool, criteria, check: str | None = None) -> str:
    lines = ["Plan: " + slug, "Autonomy: " + autonomy, "Plan branch: " + ("yes" if branch else "no"), "",
             "Pass criteria:"] + ["- " + c.strip() for c in criteria if c.strip()]
    if check:
        lines += ["", "Check: " + check]
    return "\n".join(lines) + "\n"


def set_field(desc: str, key: str, value: str | None) -> str:
    """Replace (or add, or with value None remove) one settings line of a milestone description."""
    text = str(desc or "")
    pat = re.compile(r"(?im)^[ \t]*%s[ \t]*:.*$\n?" % re.escape(key))
    text = pat.sub("", text)
    if value is None:
        return text
    # settings sit above the criteria; a Check line goes last
    head = _CRIT_HEAD.search(text)
    line = "%s: %s\n" % (key, value)
    if key.lower() == "check" or not head:
        return text.rstrip("\n") + ("\n\n" if key.lower() == "check" else "\n") + line
    return text[:head.start()] + line + text[head.start():]


# ---- state ------------------------------------------------------------------------------------------
GATE_LABEL = "gk:gate"
CHECK_LABELS = {"pending": "gk:check-pending", "pass": "gk:check-pass", "fail": "gk:check-fail"}


def milestone_state(ms: dict, earlier_open: bool) -> str:
    """later | open | ready-to-check | checking | check-failed | check-passed | passed.

    ms carries: closed (the GitHub milestone), items (each with a state), check (None, pending, pass, fail)."""
    if ms.get("closed"):
        return "passed"
    if earlier_open:
        return "later"
    items = ms.get("items") or []
    if not items or any(i["state"] != "closed" for i in items):
        return "open"
    chk = ms.get("check")
    if chk == "pending":
        return "checking"
    if chk == "pass":
        return "check-passed"
    if chk == "fail":
        return "check-failed"
    return "ready-to-check"


def next_rung(steps_logged: int) -> int | None:
    """The rescue rung to try now (1 send it on, 2 a fresh session, 3 the owner), or None when all were tried."""
    nxt = int(steps_logged) + 1
    return nxt if nxt <= MAX_RUNGS else None
