"""Where onboarding covers each setting: asked, a safe default that is explained, or listed as advanced.

One row per preference-catalogue key, per profile-schema key the catalogue does not list, and per structured
store. `gnomonkit setup coverage` prints it; docs/PREFERENCES.md carries the same table (a test keeps it current)
and a test refuses any setting that falls in no class.

Classes:
  asked        a question in the onboarding skill (the default set in step 2, the memory step, the machine
               questions at session start), with its default offered
  terminal     asked by `gnomonkit setup security` in the user's own terminal: permissions an agent may not set
  advanced     not asked unless the user says "advanced"; works at its default; `profile set` changes it
  environment  not asked; works at its default; an environment variable (or the board) changes it
  recorded     written by setup itself, not a question
  later        in the catalogue, not read by any component yet (its build part is named); nothing to set
Rows a release asks about after an update (a `Release-Ask` in the core plugin's notes) say so.
"""
from __future__ import annotations

import os
import sys

from . import _common as C

CLASSES = ("asked", "terminal", "advanced", "environment", "recorded", "later")
SECURITY_STORES = ("grants", "folder-trust", "token-access", "ci-runners")
STEP2 = "onboarding step 2 (the default set)"
MACHINE = "session start: the machine questions"


def _catalogue():
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.append(hooks)
    import gk_prefs_catalogue as cat
    return cat


def _asked_on_update() -> dict:
    """{setting key: [OS names, or [] for every OS]} from the notes the core plugin carries. The table
    describes every OS (each ask names its own), so it reads the notes for all of them, not only the
    ones for the OS it runs on."""
    try:
        from . import _whatsnew as W
        out: dict = {}
        for e in W.load_notes(os_name="all"):
            for a in e.get("ask") or []:
                out.setdefault(a["key"], a["os"])
        return out
    except Exception:  # noqa: BLE001
        return {}


def _default_text(v) -> str:
    if v is None or (not v and not isinstance(v, (bool, int, float))):
        return "(none)"
    if isinstance(v, (list, tuple)):
        v = ", ".join(str(x) for x in v)
    text = str(v)
    return text if len(text) <= 40 else text[:37] + "..."


def rows() -> list:
    """[(key, default, class, where)] in catalogue order, then schema-only keys, then stores."""
    cat = _catalogue()
    on_update = _asked_on_update()
    out = []

    def place(key, default, option, env):
        s = C.SCHEMA_BY_KEY.get(key)
        if key == "acknowledged.disclaimer":
            return "recorded", "onboarding step 1 (the disclaimer)"
        if key.startswith("blocks."):
            return "terminal", "`setup security` (its `blocks setup` part), or the board's switches"
        if key in ("machine.shell", "machine.kind"):
            return "asked", MACHINE
        if key == "working.remote":
            return "asked", STEP2 + ", saved by `setup remote on|off`"
        if key == "dispatch.primary_client":
            return "asked", STEP2 + " (the agent-view question; `setup remote on` sets it too)"
        if key in ("plan.label", "plan.bill_day"):
            return "asked", STEP2 + " (the plan question, saved by `plan set`; skipped: unknown)"
        if s is not None and s.group == "default":
            return "asked", STEP2
        if s is not None:
            return "advanced", "onboarding step 4 on request; `profile set`"
        p = cat.BY_KEY.get(key)
        if p is not None and p.later:
            return "later", "not read yet (arrives in build part %d)" % p.later
        names = list(env) or (["GNOMONKIT_" + option] if option else [])
        if names:
            return "environment", "`%s`" % names[0]
        return "environment", "the board (Preferences)"

    seen = set()
    for p in cat.PREFS:
        cls, where = place(p.key, p.default, p.option, p.env)
        if p.key in on_update:
            oses = on_update[p.key]
            where += "; asked after the update that adds it%s" % (" (%s)" % ", ".join(oses) if oses else "")
        out.append((p.key, _default_text(p.default), cls, where))
        seen.add(p.key)
    for s in C.SCHEMA:
        if s.key not in seen:
            cls, where = place(s.key, s.default, s.option, ())
            out.append((s.key, _default_text(s.default), cls, where))
    for st in cat.STORES:
        if st.name in SECURITY_STORES:
            out.append(("[store] " + st.name, "(empty)", "terminal", "`setup security`, or the board"))
        else:
            out.append(("[store] " + st.name, "(empty)", "environment", "its own command or the board (`%s`)"
                        % st.file))
    return out


def markdown() -> str:
    lines = ["| Setting | Default | Covered as | Where |", "|---|---|---|---|"]
    for key, default, cls, where in rows():
        lines.append("| `%s` | %s | %s | %s |" % (key, default.replace("|", "/"), cls, where))
    return "\n".join(lines)


def summary() -> str:
    counts: dict = {}
    for _k, _d, cls, _w in rows():
        counts[cls] = counts.get(cls, 0) + 1
    return ", ".join("%d %s" % (counts[c], c) for c in CLASSES if counts.get(c))
