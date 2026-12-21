"""The owner page's saved HTML: read its items, take an answered one off, route an answer to the item's session.

The owner page is one HTML file the orchestrator publishes (docs/WHAT-NEEDS-YOU.md); each item is a
`<section id="ID" data-ask="Yes|No|...">` with an `<h2>` title that names its work item (`owner/name#N`) or an
`<a href="https://github.com/owner/name/issues/N">` link. Its path is dispatch.owner_page_html, else
$GNOMONKIT_HOME/dispatch/owner-page/index.html.

An answer is delivered word for word to the session that owns the item, never through the orchestrator unless the
item is its own: the session that asked for it (the owner queue's sessions for its ref), else the item's project's
primary. The answered section is removed from the HTML in the same run, so the page and the phone stop showing it;
republishing the page is the drain's model step (interjector/drain.py), because only a Claude session can publish.

Standard library only; everything that reads sessions or sends is injected.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
from pathlib import Path

_SECTION = re.compile(r'<section id="([^"]+)" data-ask="([^"]*)">(.*?)</section>\s*', re.S)
_H2 = re.compile(r"<h2>(.*?)</h2>", re.S)
_TAG = re.compile(r"<[^>]+>")
_REF = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+)\b")
_ISSUE = re.compile(r"https://github\.com/([^/\"]+)/([^/\"]+)/(?:issues|pull)/(\d+)")


def page_path(setting: str = "") -> Path:
    if setting:
        return Path(os.path.expanduser(setting))
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "owner-page" / "index.html"


def _text(fragment: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", fragment or "")).split())


def items(page: str) -> list:
    """[{id, title, ref, project, options}] in page order."""
    out = []
    for m in _SECTION.finditer(page or ""):
        sid, ask, body = html.unescape(m.group(1)), html.unescape(m.group(2)), m.group(3)
        h2 = _H2.search(body)
        title = _text(h2.group(1)) if h2 else sid
        ref = ""
        rm = _REF.search(title)
        if rm:
            ref = rm.group(1)
        else:
            um = _ISSUE.search(body)
            if um:
                ref = f"{um.group(1)}/{um.group(2)}#{um.group(3)}"
        project = ref.split("#")[0].split("/")[-1] if ref else ""
        out.append({"id": sid, "title": title, "ref": ref, "project": project,
                    "options": [o.strip() for o in ask.split("|") if o.strip()]})
    return out


def remove(page: str, ids) -> tuple:
    """(the page without the sections whose ids are given, the ids removed)."""
    want = {str(i) for i in ids}
    gone = []

    def cut(m):
        sid = html.unescape(m.group(1))
        if sid in want:
            gone.append(sid)
            return ""
        return m.group(0)
    return _SECTION.sub(cut, page or ""), gone


def remove_from_file(path: Path, ids) -> list:
    """Take the sections off the saved page (written atomically); the ids removed. A missing page removes nothing."""
    try:
        page = path.read_text(encoding="utf-8")
    except OSError:
        return []
    new, gone = remove(page, ids)
    if gone:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, path)
    return gone


def digest_of(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def answer_text(item: dict, verdict: str, note: str = "", via: str = "on the owner page", at: str = "") -> str:
    """The message the owning session gets: the owner's words exactly as given (never trimmed or reflowed), with
    what they answer and when. The item's title is quoted on one line: it is the session's own text, not the owner's."""
    title = " ".join(str(item.get("title") or "").split())
    lines = [f"The owner answered {via}" + (f" at {at}" if at else "")
             + " (delivered by script, word for word; not a question to ask again).",
             f"Item {item.get('id')}" + (f" of project {item['project']}" if item.get("project") else "")
             + (f" ({item['ref']})" if item.get("ref") else "") + f", titled: {json.dumps(title, ensure_ascii=False)}",
             f"Answer: {verdict}"]
    if note:
        lines.append(f"Note: {note}")
    lines.append("Act on it; report what you did with `dispatch.py report`.")
    return "\n".join(lines)


def same_ref(a, b) -> bool:
    """Two work item refs name the same item: owner/name#N compared whole (case ignored); a ref written without its
    owner (name#N) matches on name#N only when the other has none either."""
    a, b = str(a or "").strip().lower(), str(b or "").strip().lower()
    if not a or not b:
        return False
    if ("/" in a) == ("/" in b):
        return a == b
    return False


def owner_of(item: dict, sessions: list, owner_queue: list, orchestrator: str = "") -> str:
    """The session id the answer goes to. `sessions`: [{id, name, project, role, live}] (project = folder name);
    `owner_queue`: [{ref, sessions: [names]}]. The session the item names (`owner`) when it is live, else the asker
    when it is live, else the item's project's live primary, else the orchestrator (the item is nobody else's)."""
    named = str(item.get("owner") or "")
    proj = str(item.get("project") or "").lower()
    if named:                       # the item names the session that owns its answer: one of its own project's only
        for s in sessions:
            if s.get("live") and named in (str(s.get("name") or ""), str(s.get("id") or "")) \
                    and (not proj or str(s.get("project") or "").lower() == proj):
                return str(s.get("id"))
    ref = str(item.get("ref") or "")
    if ref:                         # the session that asked: one of the item's own project's only, the whole ref
        askers = {n for q in owner_queue or [] if isinstance(q, dict) and same_ref(q.get("ref"), ref)
                  for n in q.get("sessions") or []}
        for s in sessions:
            if s.get("live") and (s.get("name") in askers) \
                    and (not proj or str(s.get("project") or "").lower() == proj):
                return str(s.get("id"))
    if proj:
        for s in sessions:
            if s.get("live") and s.get("role") == "primary" and str(s.get("project") or "").lower() == proj:
                return str(s.get("id"))
    return orchestrator
