"""gnomonkit audit: look at a newly connected project and say what belongs in your overlay.

    gnomonkit audit [DIR] [--overlay DIR] [--report FILE] [--apply]

The audit reads the project's layout (ICM-aware: a CLAUDE.md that routes, a CONTEXT.md per work
area, numbered stage folders), finds the project-local skills and rule files that look portable,
checks whether you have an overlay, and ends with a report: what it found, what it proposes to
move, and the steps to a first overlay when there is none.

It is a read-only pass until you confirm. What it reads and never touches is in docs/AUDIT.md:
file names, front matter, the first lines of CLAUDE.md and CONTEXT.md files, and settings.json hook
names; never secrets files, never symbolic links, never file contents in the report beyond a skill's
one-line description. `--apply` copies portable skills into the overlay's plugin after you type the
confirmation word in a terminal; it never deletes or overwrites, and the originals stay.

The report prints as Markdown, or, with --report FILE, is written there: a .html file is a
report page (the report-pages template, one verdict per proposal), anything else is Markdown.

Exit 0 on a completed audit, 2 on a refusal or a bad argument.
"""
from __future__ import annotations

import datetime
import html
import importlib
import os
import re

from . import _common as C
from . import overlay as O

CONFIRM_WORD = "move"
MAX_FILE = 200_000          # bytes read from any one file
MAX_SKILLS = 200
# Names the audit will not open at all: they can hold credentials.
_SECRETISH = re.compile(r"(^\.env)|\.(pem|key|p12|pfx|kdbx|keystore)$|secret|credential|token|id_rsa|\.netrc$", re.I)
_STAGE = re.compile(r"^\d{1,2}[-_ ].+")
_PATHISH = re.compile(r"(?<![\w/.:-])((?:[\w.-]+/)+[\w.-]+)")
_ROUTE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_CLAUDE_LONG = 50           # lines: past this CLAUDE.md has context files hiding in it
SKILLS_REL = ".claude/skills"


# ---- reading, narrowly ---------------------------------------------------------------------------
def _read(path: str) -> str | None:
    """Text of a regular, non-secret, non-link file up to MAX_FILE bytes; None otherwise. Never raises."""
    try:
        if os.path.islink(path) or _SECRETISH.search(os.path.basename(path)) or not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            return fh.read(MAX_FILE).decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    except OSError:
        return None


def _front_description(text: str) -> str:
    if not text.startswith("---"):
        return ""
    end = text.find("\n---", 3)
    for line in (text[3:end].split("\n") if end > 0 else []):
        if line.startswith("description:"):
            return line[len("description:"):].strip().strip("\"'")[:300]
    return ""


# ---- findings ------------------------------------------------------------------------------------
class Skill:
    def __init__(self, name: str, rel: str):
        self.name, self.rel = name, rel
        self.description = ""
        self.problem = None          # why it can't move yet
        self.portable = False
        self.why = ""                # the reason for the verdict, in a few words
        self.status = ""             # move | exists | differs | fix | keep | no-overlay


class Audit:
    def __init__(self, root: str):
        self.root = root
        self.name = os.path.basename(root)
        self.top = []                # [(name, is_dir)]
        self.icm = {}                # facts about the ICM layout
        self.layout_notes = []       # advice about the layout
        self.skills = []
        self.rules = []              # rule-like files: a human decision
        self.agent_files = []
        self.hooks = []              # hook event names in .claude/settings.json
        self.overlay = None          # overlay folder or None
        self.overlay_problem = None  # why a given overlay can't be used
        self.setup_steps = []        # when there is no overlay
        self.drift = []              # lines from the optional skills-drift check
        self.skipped = []            # what the audit declined to read, and why
        self.moves = []              # (Skill, dst_rel) the apply step will copy


def _walk_top(root: str, audit: Audit) -> list:
    files = O._walk(root)
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        entries = []
    for e in entries:
        if e in O._HEAVY or e == ".git":
            continue
        audit.top.append((e, os.path.isdir(os.path.join(root, e))))
    return files


def _scan_icm(root: str, audit: Audit, files: list) -> None:
    claude = _read(os.path.join(root, "CLAUDE.md"))
    contexts = sorted(f for f in files if f.split("/")[-1] == "CONTEXT.md")
    stages = sorted(n for n, is_dir in audit.top if is_dir and _STAGE.match(n))
    areas = sorted(n for n, is_dir in audit.top if is_dir and not n.startswith(".") and n not in O._HEAVY
                   and n not in ("docs", "tests", "test", "scripts", "src", "assets", "references", "output", "plugins"))
    routed = False
    lines = 0
    if claude is not None:
        lines = len(claude.splitlines())
        rows = [ln for ln in claude.splitlines() if _ROUTE_ROW.match(ln)]
        routed = len(rows) >= 3 and bool(re.search(r"CONTEXT\.md|go to|read", "\n".join(rows), re.I))
    audit.icm = {"claude_md": claude is not None, "claude_lines": lines, "routing_table": routed,
                 "context_files": contexts, "stage_folders": stages, "areas": areas}
    is_icm = bool(contexts or stages) or routed
    audit.icm["looks_icm"] = is_icm
    if claude is None:
        audit.layout_notes.append("No CLAUDE.md: an agent opening this folder starts with no map of it.")
    elif lines > _CLAUDE_LONG:
        audit.layout_notes.append(
            "CLAUDE.md is %d lines. Past about %d it usually holds context files in disguise: move the "
            "background for each work area into that area's CONTEXT.md and keep CLAUDE.md to the map and "
            "the routing table (context-routing)." % (lines, _CLAUDE_LONG))
    if is_icm:
        if not routed:
            audit.layout_notes.append("The folders look like an ICM workspace but CLAUDE.md has no routing table "
                                      "(task, where to go, what to read). It is the part that makes the rest work.")
        have = {c.rsplit("/", 1)[0] for c in contexts if "/" in c}
        missing = [a for a in (stages or areas) if a not in have]
        if contexts and missing:
            audit.layout_notes.append("Work areas without a CONTEXT.md: %s." % ", ".join(missing[:8]))
    elif len(areas) >= 3 and claude is not None:
        audit.layout_notes.append("%d top-level folders and no CONTEXT.md in any: if they are separate kinds of "
                                  "work, a routing table in CLAUDE.md and a CONTEXT.md each lets an agent load "
                                  "only the area it needs. If it is one codebase, ignore this." % len(areas))


def _classify_skill(root: str, skill: Skill, text: str, files_set: set) -> None:
    """Portable means it names no path inside this project and not the project itself."""
    body = text
    skill.description = _front_description(text)
    proj = os.path.basename(root).lower()
    refs = []
    for m in _PATHISH.finditer(body):
        tok = m.group(1).strip("./")
        if not tok or tok.startswith((".claude/skills/%s" % skill.name, "http")) or tok.count("/") < 1:
            continue
        top = tok.split("/")[0]
        if tok in files_set or os.path.exists(os.path.join(root, *tok.split("/"))) or \
                os.path.isdir(os.path.join(root, top)) and top not in (".claude",):
            refs.append(tok)
    if len(proj) >= 4 and re.search(r"\b%s\b" % re.escape(proj), body, re.I):
        skill.portable, skill.why = False, "names this project"
    elif refs:
        skill.portable, skill.why = False, "refers to %s in this project" % refs[0]
    else:
        skill.portable, skill.why = True, "names nothing inside this project"


def _scan_skills(root: str, audit: Audit, files: list) -> None:
    base = os.path.join(root, *SKILLS_REL.split("/"))
    if not os.path.isdir(base) or os.path.islink(base):
        return
    files_set = set(files)
    try:
        names = sorted(os.listdir(base))[:MAX_SKILLS]
    except OSError:
        return
    for n in names:
        sdir = os.path.join(base, n)
        if n.startswith(".") or os.path.islink(sdir) or not os.path.isdir(sdir):
            if os.path.islink(sdir):
                audit.skipped.append("%s/%s (a symbolic link)" % (SKILLS_REL, n))
            continue
        sk = Skill(n, "%s/%s" % (SKILLS_REL, n))
        md = os.path.join(sdir, "SKILL.md")
        text = _read(md)
        if text is None:
            sk.problem, sk.status = "has no readable SKILL.md", "fix"
        else:
            sk.problem = O.skill_problem(md)
            _classify_skill(root, sk, text, files_set)
            if sk.problem:
                sk.status = "fix"
        audit.skills.append(sk)


def _scan_rules(root: str, audit: Audit, files: list) -> None:
    for rel in O.AGENT_FILES:
        if os.path.exists(os.path.join(root, *rel.split("/"))):
            audit.agent_files.append(rel)
    for rel in files:
        parts = rel.split("/")
        fn = parts[-1]
        if not fn.lower().endswith(".md") or fn.lower() in O._NOT_RULES or parts[0] in (".claude", ".github", ".cursor"):
            continue
        if O._RULE_NAME.search(fn[:-3]) or any(p.lower() in O._RULE_DIRS for p in parts[:-1]):
            audit.rules.append(rel)
    settings = os.path.join(root, ".claude", "settings.json")
    text = _read(settings)
    if text:
        try:
            import json
            hooks = json.loads(text).get("hooks")
            if isinstance(hooks, dict):
                audit.hooks = sorted(hooks)
        except (ValueError, AttributeError):
            audit.skipped.append(".claude/settings.json (not valid JSON; its hooks were not listed)")


def _find_overlay(audit: Audit, given: str | None) -> None:
    if given:
        folder = C.resolve_path(given)
        found = O.find_overlay(folder, levels=0)
        if not found:
            audit.overlay_problem = "%s is not an overlay (it has no %s)" % (folder, O.MARKER)
            return
        audit.overlay = found
    else:
        audit.overlay = O.configured_overlay()
    if audit.overlay and C.normalise_path(audit.overlay) == C.normalise_path(audit.root):
        audit.overlay = None
        audit.overlay_problem = "this project is the overlay itself"


def _setup_steps(audit: Audit) -> None:
    parent = os.path.dirname(audit.root)
    target = os.path.join(parent, "my-overlay")
    q = O._q
    audit.setup_steps = [
        "Make a private overlay beside your projects, not inside one: %s"
        % C.command_line("overlay", "init", q(target)),
        "Create its PRIVATE remote and push it (yours to run; Gnomonkit never does): "
        "`gnomonkit overlay init` prints the commands.",
        "Connect it: %s (prints the commands; you run them)." % C.command_line("overlay", "link", q(target)),
        "Run this audit again: %s" % C.command_line("audit", q(audit.root)),
    ]


def _drift(audit: Audit) -> None:
    """Hook point for the skills-drift check. A module `skills_drift` in this package that defines
    `findings(project_root, overlay_root) -> list[str]` is called when an overlay exists; absent
    or failing, the audit says nothing about drift rather than failing."""
    if not audit.overlay:
        return
    try:
        mod = importlib.import_module(__package__ + ".skills_drift")
    except ImportError:
        return
    fn = getattr(mod, "findings", None)
    if callable(fn):
        try:
            audit.drift = [str(x) for x in fn(audit.root, audit.overlay)][:50]
        except Exception as e:  # noqa: BLE001 - an optional extra must not break the audit
            audit.skipped.append("skills drift check (failed: %s)" % type(e).__name__)


def _decide_moves(audit: Audit) -> None:
    for sk in audit.skills:
        if sk.status == "fix":
            continue
        if not sk.portable:
            sk.status = "keep"
        elif not audit.overlay:
            sk.status = "no-overlay"
        else:
            dst_rel = "plugins/overlay/skills/%s" % sk.name
            dst = os.path.join(audit.overlay, *dst_rel.split("/"))
            src = os.path.join(audit.root, *sk.rel.split("/"))
            if os.path.lexists(dst):
                sk.status = "exists" if _same_tree(src, dst) else "differs"
            else:
                sk.status = "move"
                audit.moves.append((sk, dst_rel))


def _same_tree(a: str, b: str) -> bool:
    def listing(r):
        out = {}
        for folder, dirs, fs in os.walk(r):
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(folder, d)))
            for f in fs:
                p = os.path.join(folder, f)
                out[os.path.relpath(p, r).replace(os.sep, "/")] = p
        return out
    la, lb = listing(a), listing(b)
    return set(la) == set(lb) and all(O._same(la[k], lb[k]) for k in la)


def run_audit(root: str, overlay_arg: str | None = None) -> Audit:
    audit = Audit(root)
    files = _walk_top(root, audit)
    _scan_icm(root, audit, files)
    _scan_skills(root, audit, files)
    _scan_rules(root, audit, files)
    _find_overlay(audit, overlay_arg)
    if not audit.overlay and not audit.overlay_problem:
        _setup_steps(audit)
    _decide_moves(audit)
    _drift(audit)
    return audit


# ---- the report ----------------------------------------------------------------------------------
_STATUS_TEXT = {
    "move": "proposed: copy into your overlay",
    "exists": "already in your overlay, identical",
    "differs": "in your overlay but different: merge by hand",
    "fix": "fix before it can move",
    "keep": "keep here",
    "no-overlay": "portable; no overlay yet to move it to",
}


def _summary(a: Audit) -> str:
    portable = sum(1 for s in a.skills if s.portable and s.status != "fix")
    bits = ["%d project skill%s (%d portable)" % (len(a.skills), "" if len(a.skills) == 1 else "s", portable)]
    if a.rules:
        bits.append("%d rule-like file%s" % (len(a.rules), "" if len(a.rules) == 1 else "s"))
    if a.icm.get("looks_icm"):
        bits.append("an ICM-style layout")
    if a.overlay:
        tail = "%d to move to your overlay" % len(a.moves)
    elif a.overlay_problem:
        tail = "overlay: %s" % a.overlay_problem
    else:
        tail = "no overlay yet"
    return "%s; %s." % ("; ".join(bits), tail)


def report_sections(a: Audit) -> list:
    """[(id, title, [lines], ask)]: the report as sections; ask is a data-ask options string or None."""
    out = []
    lay = ["Top level: %s." % (", ".join(n + ("/" if d else "") for n, d in a.top[:30]) or "(empty)")]
    ic = a.icm
    if ic.get("looks_icm"):
        lay.append("ICM-style: %d CONTEXT.md file%s, %d stage folder%s, routing table %s."
                   % (len(ic["context_files"]), "" if len(ic["context_files"]) == 1 else "s",
                      len(ic["stage_folders"]), "" if len(ic["stage_folders"]) == 1 else "s",
                      "present" if ic["routing_table"] else "missing"))
    lay += a.layout_notes
    out.append(("layout", "Layout", lay, None))
    if a.skills:
        for sk in a.skills:
            lines = ["%s (%s)" % (_STATUS_TEXT.get(sk.status, sk.status), sk.why or sk.problem or "")]
            if sk.description:
                lines.append("Description: " + sk.description)
            if sk.problem:
                lines.append("Problem: SKILL.md %s." % sk.problem)
            ask = "Move|Keep here|Talk first" if sk.status in ("move", "no-overlay") else None
            out.append(("skill-" + sk.name, "Skill: " + sk.name, lines, ask))
    else:
        out.append(("skills", "Skills", ["No project-local skills under %s." % SKILLS_REL], None))
    other = []
    for rel in a.rules[:20]:
        other.append("%s reads like rules: the ones that apply in every project belong in an overlay skill. "
                     "Left as it is; turning it into a skill is your call." % rel)
    if len(a.rules) > 20:
        other.append("%d more files read like rules." % (len(a.rules) - 20))
    for rel in a.agent_files:
        other.append("%s holds instructions for other agent tools; not read, not moved." % rel)
    if a.hooks:
        other.append("Project hooks (%s) run only here. To run one everywhere it moves to the overlay's hooks, "
                     "one at a time." % ", ".join(a.hooks))
    if other:
        out.append(("rules", "Rules and hooks (your decision)", other, None))
    if a.overlay:
        ov = ["Overlay: %s." % a.overlay, "%d skill%s will be copied; nothing is deleted or overwritten."
              % (len(a.moves), "" if len(a.moves) == 1 else "s")]
        if a.moves:
            ov.append("To make the copies, in a terminal: %s"
                      % C.command_line("audit", O._q(a.root), "--overlay", O._q(a.overlay), "--apply"))
        out.append(("overlay", "Overlay", ov, None))
    elif a.overlay_problem:
        out.append(("overlay", "Overlay", [a.overlay_problem[0].upper() + a.overlay_problem[1:] + "."], None))
    else:
        out.append(("overlay", "Overlay setup", ["You have no overlay connected. Steps:"]
                    + ["%d. %s" % (i + 1, s) for i, s in enumerate(a.setup_steps)], "Set it up|Not now|Talk first"))
    if a.drift:
        out.append(("drift", "Skills drift", a.drift, None))
    if a.skipped:
        out.append(("skipped", "Not read", ["Left unread on purpose: " + "; ".join(a.skipped[:20]) + "."], None))
    return out


def render_markdown(a: Audit) -> str:
    lines = ["# Gnomonkit audit: %s" % a.name, "", "As of %s. %s" % (datetime.date.today().isoformat(), _summary(a)), ""]
    for _id, title, body, _ask in report_sections(a):
        lines.append("## " + title)
        lines += ["- " + b if not re.match(r"\d+\. ", b) else b for b in body]
        lines.append("")
    lines.append("Nothing was changed. This report only reads; --apply copies after you confirm.")
    return "\n".join(lines) + "\n"


def render_html(a: Audit) -> str:
    tpl_path = os.path.join(C.core_dir(), "skills", "report-pages", "template.html")
    try:
        with open(tpl_path, encoding="utf-8") as fh:
            tpl = fh.read()
    except OSError as e:
        raise C.CommandError("can't read the report-pages template (%s); write the report as Markdown instead" % e)
    title = "Audit: " + a.name
    secs = ['<section id="answer" data-ask><h2>The answer</h2><p>%s</p></section>' % html.escape(_summary(a))]
    for sid, stitle, body, ask in report_sections(a):
        sid = re.sub(r"[^A-Za-z0-9_-]+", "-", sid)
        attr = ' data-ask="%s"' % html.escape(ask, quote=True) if ask else ""
        secs.append('<section id="%s"%s><h2>%s</h2>%s</section>'
                    % (sid, attr, html.escape(stitle), "".join("<p>%s</p>" % html.escape(b) for b in body)))
    page = tpl.replace("<title>Report title</title>", "<title>%s</title>" % html.escape(title), 1)
    page = page.replace("<h1>Report title</h1>", "<h1>%s</h1>" % html.escape(title), 1)
    page = re.sub(r'<p class="meta">.*?</p>', lambda m: '<p class="meta">As of %s · what the audit found and proposes</p>'
                  % datetime.date.today().isoformat(), page, count=1, flags=re.S)
    return re.sub(r"<main>.*?</main>", lambda m: "<main>\n" + "\n".join(secs) + "\n</main>", page, count=1, flags=re.S)


# ---- the command ---------------------------------------------------------------------------------
def _copy_skill(a: Audit, sk: Skill, dst_rel: str) -> int:
    src = os.path.join(a.root, *sk.rel.split("/"))
    n = 0
    for folder, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in O._HEAVY and not os.path.islink(os.path.join(folder, d)))
        for fn in sorted(files):
            p = os.path.join(folder, fn)
            if os.path.islink(p) or _SECRETISH.search(fn):
                continue
            rel = os.path.relpath(p, src).replace(os.sep, "/")
            with open(p, "rb") as fh:
                data = fh.read()
            if O._write_new(a.overlay, "%s/%s" % (dst_rel, rel), data):
                n += 1
    return n


def cmd_audit(args) -> int:
    root = C.resolve_path(args.dir or os.getcwd())
    if not os.path.isdir(root):
        raise C.CommandError("%s is not a folder" % root)
    if os.path.isfile(os.path.join(root, O.MARKER)):
        raise C.CommandError("%s is an overlay: audit looks at a project, then moves its portable parts into an "
                             "overlay. Check an overlay with %s" % (root, C.command_line("overlay", "check", O._q(root))))
    a = run_audit(root, args.overlay)
    if args.apply:
        if not a.overlay:
            raise C.CommandError("--apply needs an overlay: %s" % (a.overlay_problem or "none is connected"))
        top = O.repo_top(a.overlay)
        if top:
            _ok, public, _n, _s = O.visibility_report(a.overlay)
            if public:
                raise C.CommandError("refused: %s Skills are not copied into a public repository." % public[0])
        if not a.moves:
            print(render_markdown(a))
            print("Nothing to copy.")
            return 0
        print("Will copy into %s (nothing is deleted or overwritten; the originals stay):" % a.overlay)
        for sk, dst in a.moves:
            print("  %s -> %s" % (sk.rel, dst))
        C.require_tty(CONFIRM_WORD, "Type %s to copy these: " % CONFIRM_WORD)
        done = 0
        for sk, dst in a.moves:
            done += _copy_skill(a, sk, dst)
        print("Copied %d file%s. Review and commit in the overlay yourself: nothing was committed. "
              "Remove the originals here once the overlay works." % (done, "" if done == 1 else "s"))
        return 0
    text = render_html(a) if args.report and args.report.lower().endswith((".html", ".htm")) else render_markdown(a)
    if args.report:
        C.atomic_write(os.path.abspath(args.report), text)
        print("Wrote the report to %s. %s" % (os.path.abspath(args.report), _summary(a)))
    else:
        print(text, end="")
    return 0


def register(sub) -> None:
    p = sub.add_parser("audit", help="audit a project: layout, portable skills and rules, overlay setup, a report",
                       description=__doc__.split("\n\n")[0])
    p.add_argument("dir", metavar="DIR", nargs="?", help="the project (default: the current folder)")
    p.add_argument("--overlay", metavar="DIR", help="the overlay to move into (default: the one your profile is in)")
    p.add_argument("--report", metavar="FILE", help="write the report here (.html makes a report page)")
    p.add_argument("--apply", action="store_true",
                   help="copy the proposed skills into the overlay after you type the confirmation word in a terminal")
    p.set_defaults(func=cmd_audit)
