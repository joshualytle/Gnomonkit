"""gnomonkit boundary: what stays on this machine and what can reach a remote, per Gnomonkit piece.

    gnomonkit boundary [--json]

One line per piece: where its data can go (local, remote, off, or check), the setting that decides it,
that setting's current value and where the value came from (an environment variable, the personal
profile, or the default). `check` means the piece is a separate tool whose own configuration decides.

Read-only: it reads settings and the cached memory-backend detection, and contacts nothing. It covers
Gnomonkit's own pieces only. Claude Code itself sends the conversation to the model provider whatever
this says.
"""
from __future__ import annotations

import json
import os
from urllib.parse import urlparse

from . import _common as C

LOCAL, REMOTE, OFF, CHECK = "local", "remote", "off", "check"
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
DEFAULT_OLLAMA = "http://127.0.0.1:11434"


def _env(*names: str) -> tuple:
    """(value, name) of the first environment variable set, else ("", "")."""
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v, n
    return "", ""


def _value(key: str, env: tuple = ()) -> tuple:
    """(value, source): the environment names in env first, then the setting's own precedence."""
    v, n = _env(*env)
    if v:
        return v, n
    if key in C.SCHEMA_BY_KEY:
        return C.setting(key)
    v = C.profile_value(key)
    return (v, "personal profile") if v is not None else (None, "default")


def _loopback(url: str) -> bool:
    u = urlparse(url)
    return u.scheme in ("http", "https") and (u.hostname or "").lower() in LOOPBACK


def _show(v) -> str:
    if v is None or v == "" or v == []:
        return "(not set)"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v)
    return str(v)


def _row(piece, where, setting, value, source, detail) -> dict:
    return {"piece": piece, "where": where, "setting": setting, "value": _show(value), "source": source,
            "detail": detail}


def history_index() -> list:
    rows = []
    for key, env, piece in (("memory.history", "GNOMONKIT_HISTORY", "history index"),
                            ("memory.lessons", "GNOMONKIT_LESSONS", "lessons")):
        value, source = _value(key, (env,))
        try:
            on, why = C.memory_feature(key, env)
        except Exception:  # noqa: BLE001 - a failed detection never stops the report
            on, why = True, "auto"
        rows.append(_row(piece, LOCAL if on else OFF, key, value or "auto", source,
                         "files under the Gnomonkit home; never sent anywhere" if on else why))
    return rows


def history_companion() -> dict:
    try:
        st = C.mempalace_status()
    except Exception:  # noqa: BLE001
        st = {}
    found = bool(st.get("installed") or st.get("mcp"))
    value, source = _value("memory.backends")
    if not found:
        return _row("history companion", OFF, "memory.backends", value, source, "no memory backend found here")
    return _row("history companion", CHECK, "memory.backends", value, source,
                "%s is set up here; its own configuration decides whether a remote embedding endpoint, a "
                "server storage backend or a shared hub is used" % C.backend_label(st))


def orchestrator() -> dict:
    mode, source = _value("orchestrator.mode", ("GNOMONKIT_ORCHESTRATOR_MODE",))
    mode = str(mode or "off").lower()
    if mode == "off":
        return _row("skill orchestrator", OFF, "orchestrator.mode", mode, source, "no model reads your messages")
    if mode == "claude":
        return _row("skill orchestrator", REMOTE, "orchestrator.mode", mode, source,
                    "the last few messages go to Claude through your own login")
    if mode == "api":
        return _row("skill orchestrator", REMOTE, "orchestrator.mode", mode, source,
                    "the last few messages go to the Anthropic API")
    if mode == "ollama":
        url, _ = _env("GNOMONKIT_OLLAMA_URL")
        url = url or DEFAULT_OLLAMA
        if _loopback(url):
            return _row("skill orchestrator", LOCAL, "orchestrator.mode", mode, source,
                        "a local Ollama server at %s" % url)
        return _row("skill orchestrator", OFF, "orchestrator.mode", mode, source,
                    "GNOMONKIT_OLLAMA_URL is not a loopback address, so the orchestrator refuses it")
    return _row("skill orchestrator", OFF, "orchestrator.mode", mode, source, "not a known mode")


def release_summary() -> dict:
    url, src = _env("CLAUDE_PLUGIN_OPTION_OLLAMA_URL", "GNOMONKIT_OLLAMA_URL")
    if not url:
        return _row("release review summary", OFF, "ollama_url", None, "default",
                    "no local model writes release summaries")
    if not _loopback(url):
        return _row("release review summary", OFF, "ollama_url", url, src,
                    "not a loopback address, so the review refuses it")
    return _row("release review summary", LOCAL, "ollama_url", url, src, "the diff stays on this machine")


def release_review() -> dict:
    return _row("release review downloads", REMOTE, "(none: runs when you ask for a review)", None, "default",
                "reads public package registries and code hosts; sends only the package names and versions")


def plugin_updates() -> dict:
    return _row("plugin update check", REMOTE, "(none: the marketplaces you added)", None, "default",
                "reads plugin versions from each marketplace's GitHub repository; sends nothing of yours")


def _tracker(piece, key, unset_where, unset_detail, set_detail) -> dict:
    value, source = _value(key)
    if not value:
        return _row(piece, unset_where, key, value, source, unset_detail)
    host = "Azure DevOps" if "dev.azure.com" in str(value).lower() else "GitHub"
    return _row(piece, REMOTE, key, value, source, set_detail % host)


def work_items() -> dict:
    return _tracker("work items", "work.repo", REMOTE,
                    "items go to the current project's own repository when it is private; cross-project "
                    "items need work.repo",
                    "items that cross projects go to that %s tracker")


def corrections() -> dict:
    return _tracker("learned triggers", "corrections.repo", OFF, "nothing is filed",
                    "your corrections are filed as issues in that %s tracker")


def dispatch_hosts() -> dict:
    value, source = _value("dispatch.hosts", ("GNOMONKIT_DISPATCH_HOSTS",))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = []
    names = [str(h.get("name")) for h in value if isinstance(h, dict) and h.get("name")] \
        if isinstance(value, list) else []
    if not names:
        return _row("dispatch hosts", LOCAL, "dispatch.hosts", None, source, "sessions start on this machine only")
    return _row("dispatch hosts", REMOTE, "dispatch.hosts", names, source,
                "dispatch can start sessions on these other machines")


def remote_control() -> dict:
    value, source = _value("working.remote")
    if str(value or "no").lower() == "yes":
        return _row("Remote Control", REMOTE, "working.remote", value, source,
                    "sessions start with Remote Control, so they can be reached from claude.ai")
    return _row("Remote Control", LOCAL, "working.remote", value or "no", source,
                "sessions are not opened to Remote Control by Gnomonkit")


def alerts() -> dict:
    value, source = _value("alerts.destination")
    if value in ("slack", "email"):
        return _row("alerts", REMOTE, "alerts.destination", value, source, "alerts you add are sent by %s" % value)
    return _row("alerts", LOCAL if value == "none" else OFF, "alerts.destination", value, source,
                "alerts stay where they are raised")


def portal() -> dict:
    return _row("portal", LOCAL, "portal serve --host (per run)", "127.0.0.1", "default",
                "loopback unless started with another --host or behind a proxy; a token guards any other bind")


def shared_mcp() -> dict:
    return _row("shared MCP servers", LOCAL, "(none)", None, "default",
                "one copy per machine, reached on loopback addresses only")


PIECES = (history_index, history_companion, orchestrator, release_summary, release_review, plugin_updates,
          work_items, corrections, dispatch_hosts, remote_control, alerts, portal, shared_mcp)


def report() -> list:
    rows = []
    for fn in PIECES:
        try:
            got = fn()
        except Exception as e:  # noqa: BLE001 - one unreadable setting must not hide the rest
            got = _row(fn.__name__.replace("_", " "), CHECK, "?", None, "error", "could not read: %s" % e)
        rows.extend(got if isinstance(got, list) else [got])
    return rows


def cmd_boundary(args) -> int:
    rows = report()
    if args.json:
        print(json.dumps({"pieces": rows}, indent=1))
        return 0
    w = max(len(r["piece"]) for r in rows)
    for r in rows:
        print("%-*s  %-6s  %s = %s (%s): %s" % (w, r["piece"], r["where"], r["setting"], r["value"], r["source"],
                                                r["detail"]))
    counts = {k: sum(1 for r in rows if r["where"] == k) for k in (LOCAL, REMOTE, OFF, CHECK)}
    print("\n%d local, %d remote, %d off, %d to check in the tool's own settings. Claude Code itself sends the "
          "conversation to the model provider either way." % (counts[LOCAL], counts[REMOTE], counts[OFF],
                                                               counts[CHECK]))
    return 0


def register(sub) -> None:
    p = sub.add_parser("boundary", help="what stays on this machine and what can reach a remote, per piece",
                       description=__doc__.split("\n\n", 1)[1] if __doc__ else None)
    p.add_argument("--json", action="store_true", help="print {\"pieces\": [...]}")
    p.set_defaults(func=cmd_boundary)
